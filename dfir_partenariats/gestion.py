"""API du Lot 7 DFIR (/api/dfir/partenariats/). Droits : matrice DFIR, module PARTENARIATS (1 consultation, 2 saisie, 3 validation)."""
from django.db.models import Count, Q
from rest_framework import permissions, serializers, viewsets
from rest_framework.decorators import action
from rest_framework.exceptions import PermissionDenied, ValidationError
from rest_framework.response import Response
from rest_framework.views import APIView

from dfir_socle import services as socle
from workflow.audit import AuditMixin, journaliser

from . import services
from .models import Collaboration, ContactPartenaire, ConventionPartenariat, EngagementConvention, EvaluationPartenariat, Partenaire

MODULE = "PARTENARIATS"


def _nom(u):
    return (u.get_full_name() or u.username) if u else None


def _niv(request):
    return socle.niveau(request.user, MODULE)


def _exiger(request, n):
    if _niv(request) < n:
        raise PermissionDenied("Droits insuffisants sur le module Partenariats.")


class Gestion(permissions.BasePermission):
    def has_permission(self, request, view):
        u = request.user
        return bool(u and u.is_authenticated and socle.peut(u, MODULE, 1 if request.method in permissions.SAFE_METHODS else 2))


def _validation(i):
    if i is None:
        return None
    from workflow import engine

    e = engine.etape_courante(i) if i.statut == "EN_COURS" else None
    return {"statut": i.statut, "etape": e.libelle if e else None,
            "historique": [{"etape": a.etape.libelle if a.etape else "", "acteur": _nom(a.acteur), "decision": a.decision, "commentaire": a.commentaire, "date": a.created_at}
                           for a in i.actions.select_related("etape", "acteur").order_by("created_at")]}


# ====================================================================== Partenaires
class ContactSerializer(serializers.ModelSerializer):
    class Meta:
        model = ContactPartenaire
        fields = ["id", "partenaire", "nom", "fonction", "email", "telephone", "principal"]


class PartenaireSerializer(serializers.ModelSerializer):
    categorie_libelle = serializers.CharField(source="categorie.libelle", read_only=True, default=None)
    domaines_libelles = serializers.SerializerMethodField()
    nb_conventions = serializers.IntegerField(read_only=True, default=0)
    nb_collaborations = serializers.IntegerField(read_only=True, default=0)

    class Meta:
        model = Partenaire
        fields = ["id", "nom", "sigle", "categorie", "categorie_libelle", "pays", "ville", "adresse", "site_web", "email", "telephone", "description", "domaines",
                  "domaines_libelles", "tiers", "partenaire_financier", "actif", "nb_conventions", "nb_collaborations", "created_at"]
        read_only_fields = ["created_at"]

    def get_domaines_libelles(self, o):
        return [d.libelle for d in o.domaines.all()]

    def validate_categorie(self, v):
        if v and v.type_referentiel != "CATEGORIE_PARTENAIRE":
            raise serializers.ValidationError("Choisir une catégorie de partenaire.")
        return v


class PartenaireViewSet(AuditMixin, viewsets.ModelViewSet):
    serializer_class = PartenaireSerializer
    permission_classes = [Gestion]
    http_method_names = ["get", "post", "patch", "head", "options"]

    def get_queryset(self):
        qs = (Partenaire.objects.select_related("categorie").prefetch_related("domaines")
              .annotate(nb_conventions=Count("conventions", filter=Q(conventions__statut="EN_VIGUEUR"), distinct=True), nb_collaborations=Count("collaborations", distinct=True)))
        p = self.request.query_params
        if p.get("categorie"):
            qs = qs.filter(categorie_id=p["categorie"])
        if p.get("actif") == "1":
            qs = qs.filter(actif=True)
        if p.get("search"):
            qs = qs.filter(Q(nom__icontains=p["search"]) | Q(sigle__icontains=p["search"]) | Q(ville__icontains=p["search"]) | Q(pays__icontains=p["search"]))
        return qs

    def perform_create(self, serializer):
        serializer.save(cree_par=self.request.user)

    def retrieve(self, request, *args, **kwargs):
        p = self.get_object()
        data = self.get_serializer(p).data
        data.update({
            "contacts": ContactSerializer(p.contacts.all(), many=True).data,
            "conventions": ConventionSerializer(p.conventions.all(), many=True).data,
            "collaborations": CollaborationSerializer(p.collaborations.prefetch_related("partenaires"), many=True).data,
            "evaluations": EvaluationSerializer(p.evaluations.select_related("evaluateur", "convention"), many=True).data,
            "impact": services.impact_partenaire(p),
            "droits": {"gerer": _niv(request) >= 2, "valider": _niv(request) >= 3},
        })
        return Response(data)


class ContactViewSet(AuditMixin, viewsets.ModelViewSet):
    serializer_class = ContactSerializer
    permission_classes = [Gestion]

    def get_queryset(self):
        qs = ContactPartenaire.objects.all()
        p = self.request.query_params.get("partenaire")
        return qs.filter(partenaire_id=p) if p else qs

    def _save(self, serializer):
        c = serializer.save()
        if c.principal:
            ContactPartenaire.objects.filter(partenaire=c.partenaire).exclude(pk=c.pk).update(principal=False)

    perform_create = perform_update = _save


# ====================================================================== Conventions
class EngagementSerializer(serializers.ModelSerializer):
    partie_libelle = serializers.CharField(source="get_partie_display", read_only=True)
    statut_libelle = serializers.CharField(source="get_statut_display", read_only=True)

    class Meta:
        model = EngagementConvention
        fields = ["id", "convention", "partie", "partie_libelle", "description", "echeance", "statut", "statut_libelle", "commentaire"]


class ConventionSerializer(serializers.ModelSerializer):
    partenaire_nom = serializers.CharField(source="partenaire.__str__", read_only=True)
    type_libelle = serializers.CharField(source="get_type_convention_display", read_only=True)
    statut_libelle = serializers.CharField(source="get_statut_display", read_only=True)
    situation = serializers.SerializerMethodField()
    precedente_numero = serializers.CharField(source="convention_precedente.numero", read_only=True, default=None)

    class Meta:
        model = ConventionPartenariat
        fields = ["id", "numero", "partenaire", "partenaire_nom", "type_convention", "type_libelle", "objet", "description", "signataire_lanema", "signataire_partenaire",
                  "date_signature", "date_effet", "date_echeance", "reconduction_tacite", "preavis_jours", "montant", "document", "statut", "statut_libelle",
                  "convention_precedente", "precedente_numero", "motif", "situation", "created_at"]
        read_only_fields = ["numero", "date_signature", "statut", "convention_precedente", "motif", "created_at"]

    def get_situation(self, o):
        return services.situation(o)


class ConventionViewSet(AuditMixin, viewsets.ModelViewSet):
    serializer_class = ConventionSerializer
    permission_classes = [Gestion]
    http_method_names = ["get", "post", "patch", "head", "options"]

    def get_queryset(self):
        qs = ConventionPartenariat.objects.select_related("partenaire", "convention_precedente")
        p = self.request.query_params
        if p.get("statut"):
            qs = qs.filter(statut=p["statut"])
        if p.get("partenaire"):
            qs = qs.filter(partenaire_id=p["partenaire"])
        if p.get("search"):
            qs = qs.filter(Q(objet__icontains=p["search"]) | Q(numero__icontains=p["search"]) | Q(partenaire__nom__icontains=p["search"]))
        return qs

    def perform_create(self, serializer):
        serializer.instance = services.creer_convention(serializer.validated_data, self.request.user)

    def perform_update(self, serializer):
        c = serializer.instance
        if c.statut not in ("PROJET", "REJETEE") and set(serializer.validated_data) - {"document", "description"}:
            raise ValidationError({"detail": "Convention soumise ou signée : non modifiable (renouveler ou résilier)."})
        serializer.save()

    def retrieve(self, request, *args, **kwargs):
        c = self.get_object()
        data = self.get_serializer(c).data
        data.update({"engagements": EngagementSerializer(c.engagements.all(), many=True).data, "validation": _validation(c.instance_validation),
                     "collaborations": CollaborationSerializer(c.collaborations.prefetch_related("partenaires"), many=True).data,
                     "renouvellements": [{"id": r.pk, "numero": r.numero, "statut": r.get_statut_display()} for r in c.renouvellements.all()],
                     "droits": {"gerer": _niv(request) >= 2, "valider": _niv(request) >= 3}})
        return Response(data)

    @action(detail=True, methods=["post"])
    def soumettre(self, request, pk=None):
        c = services.soumettre(self.get_object(), request.user, request)
        return self.retrieve(request, pk=c.pk)

    @action(detail=True, methods=["post"])
    def signer(self, request, pk=None):
        c = self.get_object()
        try:
            jour = serializers.DateField().to_internal_value(request.data.get("date_signature"))
        except serializers.ValidationError:
            raise ValidationError({"date_signature": "Date de signature requise."})
        services.enregistrer_signature(c, jour, request.FILES.get("document"),
                                       {k: request.data.get(k) for k in ("signataire_lanema", "signataire_partenaire")})
        journaliser(request, "UPDATE", c, changements={"statut": "EN_VIGUEUR", "signature": str(jour)})
        return self.retrieve(request, pk=c.pk)

    @action(detail=True, methods=["post"])
    def renouveler(self, request, pk=None):
        n = services.renouveler(self.get_object(), request.user)
        journaliser(request, "CREATE", n, changements={"renouvelle": n.convention_precedente.numero})
        return Response(self.get_serializer(n).data, status=201)

    @action(detail=True, methods=["post"])
    def resilier(self, request, pk=None):
        _exiger(request, 3)
        c = services.resilier(self.get_object(), request.data.get("motif", ""))
        journaliser(request, "UPDATE", c, changements={"statut": "RESILIEE", "motif": c.motif})
        return self.retrieve(request, pk=c.pk)


class EngagementViewSet(AuditMixin, viewsets.ModelViewSet):
    serializer_class = EngagementSerializer
    permission_classes = [Gestion]

    def get_queryset(self):
        qs = EngagementConvention.objects.select_related("convention")
        c = self.request.query_params.get("convention")
        return qs.filter(convention_id=c) if c else qs

    def perform_create(self, serializer):
        if serializer.validated_data["convention"].statut not in ("PROJET", "REJETEE"):
            raise ValidationError({"detail": "Les engagements se fixent avant la soumission ; ensuite seul leur suivi évolue."})
        serializer.save()

    def perform_update(self, serializer):
        if serializer.instance.convention.statut not in ("PROJET", "REJETEE") and set(serializer.validated_data) - {"statut", "commentaire"}:
            raise ValidationError({"detail": "Convention soumise : seul le suivi (statut, commentaire) est modifiable."})
        serializer.save()

    def perform_destroy(self, instance):
        if instance.convention.statut not in ("PROJET", "REJETEE"):
            raise ValidationError({"detail": "Convention soumise : engagement non supprimable."})
        instance.delete()


# ====================================================================== Collaborations
class CollaborationSerializer(serializers.ModelSerializer):
    type_libelle = serializers.CharField(source="get_type_collaboration_display", read_only=True)
    statut_libelle = serializers.CharField(source="get_statut_display", read_only=True)
    partenaires_noms = serializers.SerializerMethodField()
    convention_numero = serializers.CharField(source="convention.numero", read_only=True, default=None)
    lien = serializers.SerializerMethodField()

    class Meta:
        model = Collaboration
        fields = ["id", "partenaires", "partenaires_noms", "convention", "convention_numero", "type_collaboration", "type_libelle", "intitule", "description", "date_debut",
                  "date_fin", "lieu", "statut", "statut_libelle", "resultats", "participants_lanema", "projet_recherche", "projet_innovation", "session", "mission",
                  "publication", "lien"]

    def get_partenaires_noms(self, o):
        return [str(p) for p in o.partenaires.all()]

    def get_lien(self, o):
        for champ, lib, ref in (("projet_recherche", "Projet de recherche", "reference"), ("projet_innovation", "Projet d'innovation", "reference"),
                                ("session", "Session de formation", "code"), ("mission", "Mission d'assistance", "reference"), ("publication", "Publication", "titre")):
            obj = getattr(o, champ)
            if obj:
                return f"{lib} {getattr(obj, ref)}"
        return None

    def validate(self, attrs):
        g = lambda k: attrs.get(k, getattr(self.instance, k, None))  # noqa: E731
        if g("date_fin") and g("date_debut") and g("date_fin") < g("date_debut"):
            raise serializers.ValidationError("La date de fin précède la date de début.")
        if "partenaires" in attrs and not attrs["partenaires"]:
            raise serializers.ValidationError({"partenaires": "Au moins un partenaire."})
        c = g("convention")
        if c and "partenaires" in attrs and c.partenaire not in attrs["partenaires"]:
            raise serializers.ValidationError({"convention": "La convention doit être celle d'un des partenaires."})
        return attrs


class CollaborationViewSet(AuditMixin, viewsets.ModelViewSet):
    serializer_class = CollaborationSerializer
    permission_classes = [Gestion]

    def get_queryset(self):
        qs = Collaboration.objects.select_related("convention", "projet_recherche", "projet_innovation", "session", "mission", "publication").prefetch_related("partenaires")
        p = self.request.query_params
        if p.get("type"):
            qs = qs.filter(type_collaboration=p["type"])
        if p.get("statut"):
            qs = qs.filter(statut=p["statut"])
        if p.get("partenaire"):
            qs = qs.filter(partenaires=p["partenaire"])
        if p.get("search"):
            qs = qs.filter(Q(intitule__icontains=p["search"]) | Q(partenaires__nom__icontains=p["search"])).distinct()
        return qs

    def perform_create(self, serializer):
        if not serializer.validated_data.get("partenaires"):
            raise ValidationError({"partenaires": "Au moins un partenaire."})
        serializer.save(cree_par=self.request.user)


# ====================================================================== Évaluations
class EvaluationSerializer(serializers.ModelSerializer):
    score = serializers.FloatField(read_only=True)
    evaluateur_nom = serializers.SerializerMethodField()
    recommandation_libelle = serializers.CharField(source="get_recommandation_display", read_only=True)
    convention_numero = serializers.CharField(source="convention.numero", read_only=True, default=None)

    class Meta:
        model = EvaluationPartenariat
        fields = ["id", "partenaire", "convention", "convention_numero", "annee", "respect_engagements", "qualite_collaboration", "apports", "visibilite", "score", "impact",
                  "recommandation", "recommandation_libelle", "commentaire", "evaluateur_nom", "created_at"]
        validators = []

    def get_evaluateur_nom(self, o):
        return _nom(o.evaluateur)

    def validate(self, attrs):
        services.valider_notes(attrs)
        return attrs


class EvaluationViewSet(AuditMixin, viewsets.ModelViewSet):
    serializer_class = EvaluationSerializer
    permission_classes = [Gestion]
    http_method_names = ["get", "post", "head", "options"]

    def get_queryset(self):
        qs = EvaluationPartenariat.objects.select_related("evaluateur", "convention", "partenaire")
        p = self.request.query_params.get("partenaire")
        return qs.filter(partenaire_id=p) if p else qs

    def perform_create(self, serializer):
        _exiger(self.request, 3)
        d = serializer.validated_data
        if EvaluationPartenariat.objects.filter(partenaire=d["partenaire"], annee=d["annee"], evaluateur=self.request.user).exists():
            raise ValidationError({"detail": "Vous avez déjà évalué ce partenaire pour cette année."})
        serializer.save(evaluateur=self.request.user)


# ====================================================================== Tableau et références
class TableauView(APIView):
    permission_classes = [Gestion]

    def get(self, request):
        a = request.query_params.get("annee")
        return Response(services.tableau_de_bord(int(a) if a else None))


class ReferencesView(APIView):
    permission_classes = [Gestion]

    def get(self, request):
        from analytique.models import PartenaireFinancier
        from dfir_assistance.models import MissionAssistance
        from dfir_formateurs.models import FormateurDFIR
        from dfir_formations.models import SessionFormation
        from dfir_innovation.models import ProjetInnovation
        from dfir_recherche.models import ProjetRecherche, PublicationScientifique
        from dfir_socle.models import Referentiel
        from referentiels.models import Tiers

        return Response({
            "niveau": _niv(request),
            "categories": [{"id": r.pk, "libelle": r.libelle} for r in Referentiel.objects.filter(type_referentiel="CATEGORIE_PARTENAIRE", actif=True)],
            "domaines": [{"id": r.pk, "libelle": r.libelle} for r in Referentiel.objects.filter(type_referentiel__in=["DOMAINE_RECHERCHE", "DOMAINE_FORMATION"], actif=True)],
            "partenaires": [{"id": p.pk, "nom": str(p), "conventions": [{"id": c.pk, "numero": c.numero, "objet": c.objet} for c in p.conventions.filter(statut="EN_VIGUEUR")]}
                            for p in Partenaire.objects.filter(actif=True).prefetch_related("conventions")],
            "intervenants": [{"id": f.pk, "nom": f.nom_complet} for f in FormateurDFIR.objects.filter(actif=True).select_related("user")],
            "projets_recherche": [{"id": p.pk, "libelle": f"{p.reference} · {p.titre}"} for p in ProjetRecherche.objects.exclude(statut__in=("REJETE",))],
            "projets_innovation": [{"id": p.pk, "libelle": f"{p.reference} · {p.titre}"} for p in ProjetInnovation.objects.all()],
            "sessions": [{"id": s.pk, "libelle": f"{s.code} · {s.formation.titre}"} for s in SessionFormation.objects.exclude(statut="ANNULEE").select_related("formation")[:200]],
            "missions": [{"id": m.pk, "libelle": f"{m.reference} · {m.objet}"} for m in MissionAssistance.objects.exclude(statut="ANNULEE")],
            "publications": [{"id": p.pk, "libelle": p.titre} for p in PublicationScientifique.objects.all()[:200]],
            "tiers": [{"id": t.pk, "nom": t.raison_sociale} for t in Tiers.objects.all()[:500]],
            "partenaires_financiers": [{"id": p.pk, "nom": p.nom} for p in PartenaireFinancier.objects.filter(actif=True)],
        })
