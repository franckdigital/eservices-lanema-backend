"""API du Lot 4 DFIR (/api/dfir/recherche/gestion/). Droits : matrice DFIR, module RECHERCHE (1 consultation, 2 saisie,
3 validation). Le responsable scientifique et l'équipe d'un projet tiennent son planning, déposent les rapports et
saisissent résultats et publications ; la validation des étapes revient au niveau validation."""
from django.db.models import Count, Q
from rest_framework import permissions, serializers, viewsets
from rest_framework.decorators import action
from rest_framework.exceptions import PermissionDenied, ValidationError
from rest_framework.response import Response
from rest_framework.views import APIView

from dfir_socle import services as socle
from workflow.audit import AuditMixin, journaliser

from . import services
from .models import EtapeProjet, ProjetRecherche, PublicationScientifique, RapportRecherche, RecommandationRecherche, VersionRapport

MODULE = "RECHERCHE"


def _nom(u):
    return (u.get_full_name() or u.username) if u else None


def _niv(request):
    return socle.niveau(request.user, MODULE)


def _exiger(request, n):
    if _niv(request) < n:
        raise PermissionDenied("Droits insuffisants sur le module Recherche et études.")


def intervenant_seul(user):
    return not socle.peut(user, MODULE, 1) and getattr(user, "formateur_dfir", None) is not None


def _mes_projets(qs, user, prefixe=""):
    f = getattr(user, "formateur_dfir", None)
    if f is None:
        return qs.none()
    return qs.filter(Q(**{f"{prefixe}responsable": f}) | Q(**{f"{prefixe}equipe__intervenant": f})).distinct()


def _peut_contribuer(request, p):
    if _niv(request) >= 2 or services.membre_de(request.user, p):
        return
    raise PermissionDenied("Réservé au service Recherche et à l'équipe du projet.")


class Acces(permissions.BasePermission):
    def has_permission(self, request, view):
        u = request.user
        return bool(u and u.is_authenticated and (socle.peut(u, MODULE, 1) or intervenant_seul(u)))


def _validation(i):
    if i is None:
        return None
    from workflow import engine

    e = engine.etape_courante(i) if i.statut == "EN_COURS" else None
    return {"statut": i.statut, "etape": e.libelle if e else None,
            "historique": [{"etape": a.etape.libelle if a.etape else "", "acteur": _nom(a.acteur), "decision": a.decision, "commentaire": a.commentaire, "date": a.created_at}
                           for a in i.actions.select_related("etape", "acteur").order_by("created_at")]}


# ====================================================================== Projets et études
class ProjetSerializer(serializers.ModelSerializer):
    type_libelle = serializers.CharField(source="get_type_projet_display", read_only=True)
    statut_libelle = serializers.CharField(source="get_statut_display", read_only=True)
    domaine_libelle = serializers.CharField(source="domaine.libelle", read_only=True, default=None)
    responsable_nom = serializers.CharField(source="responsable.nom_complet", read_only=True, default=None)
    entreprise_nom = serializers.CharField(source="entreprise.nom", read_only=True, default=None)
    demandeur_direction_nom = serializers.CharField(source="demandeur_direction.nom", read_only=True, default=None)
    diffusion_libelle = serializers.CharField(source="get_diffusion_display", read_only=True)
    avancement = serializers.SerializerMethodField()
    nb_etapes_retard = serializers.SerializerMethodField()

    class Meta:
        model = ProjetRecherche
        fields = ["id", "reference", "titre", "type_projet", "type_libelle", "statut", "statut_libelle", "problematique", "objectifs", "methodologie", "domaine",
                  "domaine_libelle", "responsable", "responsable_nom", "partenaires", "entreprise", "entreprise_nom", "demandeur_direction", "demandeur_direction_nom",
                  "besoin", "date_debut", "date_debut_prevue", "date_fin_prevue", "date_fin_reelle", "budget_previsionnel", "projet_finance", "resultats",
                  "resultats_exploitables", "applications", "diffusion", "diffusion_libelle", "motif", "avancement", "nb_etapes_retard"]
        read_only_fields = ["reference", "statut", "date_debut", "date_fin_reelle", "motif"]

    def get_avancement(self, o):
        return services.avancement(o)

    def get_nb_etapes_retard(self, o):
        return services.retards(o.etapes.all()).count()


CHAMPS_DOSSIER = {"titre", "type_projet", "problematique", "objectifs", "methodologie", "domaine", "responsable", "partenaires", "entreprise", "demandeur_direction",
                  "besoin", "date_debut_prevue", "date_fin_prevue", "budget_previsionnel", "projet_finance"}
CHAMPS_RESULTATS = {"resultats", "resultats_exploitables", "applications", "diffusion"}


class MembreSerializer(serializers.Serializer):
    def to_representation(self, a):
        return {"id": a.pk, "intervenant": a.intervenant_id, "nom": a.intervenant.nom_complet, "type": a.intervenant.type_intervenant, "role": a.role,
                "role_libelle": a.get_role_display(), "date_debut": a.date_debut, "date_fin": a.date_fin, "heures_prevues": a.heures_prevues,
                "heures_realisees": a.heures_realisees, "statut": a.statut, "statut_libelle": a.get_statut_display()}


class ProjetViewSet(AuditMixin, viewsets.ModelViewSet):
    serializer_class = ProjetSerializer
    permission_classes = [Acces]
    http_method_names = ["get", "post", "patch", "head", "options"]

    def get_queryset(self):
        qs = ProjetRecherche.objects.select_related("domaine", "responsable__user", "entreprise", "demandeur_direction").prefetch_related("etapes")
        p = self.request.query_params
        if intervenant_seul(self.request.user):
            qs = _mes_projets(qs, self.request.user)
        if p.get("nature") == "RECHERCHE":
            qs = qs.filter(type_projet="RECHERCHE")
        elif p.get("nature") == "ETUDE":
            qs = qs.exclude(type_projet="RECHERCHE")
        if p.get("statut"):
            qs = qs.filter(statut=p["statut"])
        if p.get("search"):
            qs = qs.filter(Q(titre__icontains=p["search"]) | Q(reference__icontains=p["search"]))
        return qs

    def perform_create(self, serializer):
        _exiger(self.request, 2)
        serializer.instance = services.creer_projet(serializer.validated_data, self.request.user)

    def perform_update(self, serializer):
        p, champs = serializer.instance, set(serializer.validated_data)
        if champs & CHAMPS_DOSSIER:
            _exiger(self.request, 2)
            if p.statut not in ("PROPOSE", "REJETE") and champs - {"date_fin_prevue", "projet_finance", "partenaires"}:
                raise ValidationError({"detail": "Projet validé : seuls l'échéance, le projet financé et les partenaires restent modifiables."})
        if champs & CHAMPS_RESULTATS:
            _peut_contribuer(self.request, p)
        if p.statut in ("ACHEVE", "ABANDONNE") and champs - CHAMPS_RESULTATS:
            raise ValidationError({"detail": "Projet clos : seule la valorisation des résultats reste modifiable."})
        serializer.save()

    def retrieve(self, request, *args, **kwargs):
        p = self.get_object()
        data = self.get_serializer(p).data
        data.update({
            "equipe": [MembreSerializer(a).data for a in p.equipe.select_related("intervenant__user").order_by("statut", "role")],
            "etapes": EtapeSerializer(p.etapes.select_related("soumise_par", "validee_par"), many=True).data,
            "rapports": RapportSerializer(p.rapports.prefetch_related("versions__depose_par", "recommandations").select_related("instance_validation"), many=True,
                                          context={"request": request}).data,
            "publications": PublicationSerializer(p.publications.all(), many=True, context={"request": request}).data,
            "validation": _validation(p.instance_validation),
            "finances": services.finances(p),
            "droits": {"gerer": _niv(request) >= 2, "valider": _niv(request) >= 3, "contribuer": _niv(request) >= 2 or services.membre_de(request.user, p)},
        })
        return Response(data)

    def _ok(self, request, p, journal):
        journaliser(request, "UPDATE", p, changements=journal)
        return self.retrieve(request, pk=p.pk)

    @action(detail=True, methods=["post"])
    def soumettre(self, request, pk=None):
        _exiger(request, 2)
        p = services.soumettre_projet(self.get_object(), request.user, request)
        return self._ok(request, p, {"statut": p.statut})

    @action(detail=True, methods=["post"])
    def equipe(self, request, pk=None):
        from dfir_formateurs.models import FormateurDFIR

        _exiger(request, 2)
        p = self.get_object()
        f = FormateurDFIR.objects.filter(pk=request.data.get("intervenant"), actif=True).first()
        if f is None:
            raise ValidationError({"intervenant": "Intervenant introuvable."})
        d = serializers.DateField(allow_null=True, required=False)
        debut = d.to_internal_value(request.data["date_debut"]) if request.data.get("date_debut") else None
        fin = d.to_internal_value(request.data["date_fin"]) if request.data.get("date_fin") else None
        services.ajouter_membre(p, f, request.data.get("role"), request.data.get("heures_prevues"), request.user, debut, fin)
        return self._ok(request, p, {"membre": f.nom_complet})

    @action(detail=True, methods=["post"], url_path=r"equipe/(?P<affectation>\d+)/retirer")
    def retirer(self, request, pk=None, affectation=None):
        _exiger(request, 2)
        p = self.get_object()
        a = p.equipe.filter(pk=affectation, statut="PREVUE").first()
        if a is None:
            raise ValidationError({"detail": "Membre introuvable ou déjà réalisé."})
        a.statut = "ANNULEE"
        a.save(update_fields=["statut"])
        return self._ok(request, p, {"retire": a.intervenant.nom_complet})

    @action(detail=True, methods=["post"])
    def achever(self, request, pk=None):
        _exiger(request, 3)
        return self._ok(request, services.cloturer_projet(self.get_object()), {"statut": "ACHEVE"})

    @action(detail=True, methods=["post"])
    def abandonner(self, request, pk=None):
        _exiger(request, 3)
        return self._ok(request, services.abandonner(self.get_object(), request.data.get("motif", "")), {"statut": "ABANDONNE"})


# ====================================================================== Étapes
class EtapeSerializer(serializers.ModelSerializer):
    statut_libelle = serializers.CharField(source="get_statut_display", read_only=True)
    soumise_par_nom = serializers.SerializerMethodField()
    validee_par_nom = serializers.SerializerMethodField()
    en_retard = serializers.SerializerMethodField()

    class Meta:
        model = EtapeProjet
        fields = ["id", "projet", "ordre", "intitule", "description", "jalon", "livrable", "date_debut", "date_fin_prevue", "date_fin_reelle", "avancement", "statut",
                  "statut_libelle", "soumise_par_nom", "validee_par_nom", "validee_le", "commentaire", "en_retard"]
        read_only_fields = ["statut", "date_fin_reelle", "validee_le", "commentaire"]

    def get_soumise_par_nom(self, o):
        return _nom(o.soumise_par)

    def get_validee_par_nom(self, o):
        return _nom(o.validee_par)

    def get_en_retard(self, o):
        from django.utils import timezone

        return o.projet.statut == "EN_COURS" and o.statut not in ("VALIDEE", "SOUMISE") and o.date_fin_prevue < timezone.localdate()

    def validate(self, attrs):
        g = lambda k: attrs.get(k, getattr(self.instance, k, None))  # noqa: E731
        if g("date_debut") and g("date_fin_prevue") and g("date_fin_prevue") < g("date_debut"):
            raise serializers.ValidationError("L'échéance précède le début.")
        if attrs.get("avancement") is not None and attrs["avancement"] > 100:
            raise serializers.ValidationError({"avancement": "Entre 0 et 100."})
        return attrs


class _ParProjet(AuditMixin, viewsets.ModelViewSet):
    permission_classes = [Acces]
    champ_projet = "projet"

    def projet_de(self, obj):
        return obj.projet

    def get_queryset(self):
        qs = super().get_queryset()
        cle = self.champ_projet
        if self.request.query_params.get("projet"):
            qs = qs.filter(**{f"{cle}_id": self.request.query_params["projet"]})
        if intervenant_seul(self.request.user):
            qs = qs.filter(**{f"{cle}__in": _mes_projets(ProjetRecherche.objects.all(), self.request.user)})
        return qs

    def perform_create(self, serializer):
        p = serializer.validated_data.get(self.champ_projet) or self.projet_de_donnees(serializer.validated_data)
        _peut_contribuer(self.request, p)
        if p.statut in ("ACHEVE", "ABANDONNE") and not self.apres_cloture:
            raise ValidationError({"detail": "Projet clos."})
        self.enregistrer(serializer)

    def projet_de_donnees(self, data):
        return None

    apres_cloture = False

    def enregistrer(self, serializer):
        serializer.save()

    def perform_update(self, serializer):
        p = self.projet_de(serializer.instance)
        _peut_contribuer(self.request, p)
        if p.statut in ("ACHEVE", "ABANDONNE") and not self.apres_cloture:
            raise ValidationError({"detail": "Projet clos."})
        serializer.save()

    def perform_destroy(self, instance):
        _peut_contribuer(self.request, self.projet_de(instance))
        instance.delete()


class EtapeViewSet(_ParProjet):
    queryset = EtapeProjet.objects.select_related("projet", "soumise_par", "validee_par")
    serializer_class = EtapeSerializer

    def perform_update(self, serializer):
        if serializer.instance.statut in ("SOUMISE", "VALIDEE"):
            raise ValidationError({"detail": "Étape soumise ou validée : non modifiable."})
        super().perform_update(serializer)
        e = serializer.instance
        if e.statut == "A_FAIRE" and e.avancement > 0:
            EtapeProjet.objects.filter(pk=e.pk).update(statut="EN_COURS")

    def perform_destroy(self, instance):
        if instance.statut in ("SOUMISE", "VALIDEE"):
            raise ValidationError({"detail": "Étape soumise ou validée : non supprimable."})
        super().perform_destroy(instance)

    @action(detail=True, methods=["post"])
    def soumettre(self, request, pk=None):
        e = self.get_object()
        _peut_contribuer(request, e.projet)
        services.soumettre_etape(e, request.user)
        journaliser(request, "UPDATE", e, changements={"statut": "SOUMISE"})
        return Response(EtapeSerializer(e).data)

    @action(detail=True, methods=["post"])
    def decider(self, request, pk=None):
        _exiger(request, 3)
        e = services.decider_etape(self.get_object(), request.user, bool(request.data.get("valider")), request.data.get("commentaire", ""))
        journaliser(request, "VALIDATE" if e.statut == "VALIDEE" else "REJECT", e, changements={"commentaire": e.commentaire})
        return Response(EtapeSerializer(e).data)


# ====================================================================== Rapports
class VersionSerializer(serializers.ModelSerializer):
    depose_par_nom = serializers.SerializerMethodField()

    class Meta:
        model = VersionRapport
        fields = ["id", "numero", "fichier", "commentaire", "depose_par_nom", "created_at"]

    def get_depose_par_nom(self, o):
        return _nom(o.depose_par)


class RecommandationSerializer(serializers.ModelSerializer):
    class Meta:
        model = RecommandationRecherche
        fields = ["id", "rapport", "description", "destinataire", "appliquee", "date_application"]


class RapportSerializer(serializers.ModelSerializer):
    type_libelle = serializers.CharField(source="get_type_rapport_display", read_only=True)
    statut_libelle = serializers.CharField(source="get_statut_display", read_only=True)
    versions = VersionSerializer(many=True, read_only=True)
    recommandations = RecommandationSerializer(many=True, read_only=True)
    validation = serializers.SerializerMethodField()

    class Meta:
        model = RapportRecherche
        fields = ["id", "projet", "titre", "type_rapport", "type_libelle", "resume", "statut", "statut_libelle", "valide", "date_creation", "date_validation", "motif",
                  "versions", "recommandations", "validation"]
        read_only_fields = ["statut", "valide", "date_validation", "motif"]

    def get_validation(self, o):
        return _validation(o.instance_validation)


class RapportViewSet(_ParProjet):
    queryset = RapportRecherche.objects.select_related("projet", "instance_validation").prefetch_related("versions", "recommandations")
    serializer_class = RapportSerializer
    http_method_names = ["get", "post", "patch", "head", "options"]

    def perform_update(self, serializer):
        if serializer.instance.statut in ("EN_VALIDATION", "VALIDE") and set(serializer.validated_data) - {"resume"}:
            raise ValidationError({"detail": "Rapport en validation ou validé : non modifiable."})
        super().perform_update(serializer)

    @action(detail=True, methods=["post"])
    def versions(self, request, pk=None):
        r = self.get_object()
        _peut_contribuer(request, r.projet)
        f = request.FILES.get("fichier")
        if not f:
            raise ValidationError({"fichier": "Fichier requis."})
        v = services.deposer_version(r, f, request.user, request.data.get("commentaire", ""))
        journaliser(request, "CREATE", v, changements={"rapport": r.titre, "version": v.numero})
        return Response(RapportSerializer(RapportRecherche.objects.get(pk=r.pk), context={"request": request}).data, status=201)

    @action(detail=True, methods=["post"])
    def soumettre(self, request, pk=None):
        r = self.get_object()
        _peut_contribuer(request, r.projet)
        services.soumettre_rapport(r, request.user, request)
        return Response(RapportSerializer(RapportRecherche.objects.get(pk=r.pk), context={"request": request}).data)


class RecommandationViewSet(_ParProjet):
    """Valorisation : recommandations issues des rapports et suivi de leur application (y compris après la clôture)."""

    queryset = RecommandationRecherche.objects.select_related("rapport__projet")
    serializer_class = RecommandationSerializer
    champ_projet = "rapport__projet"
    apres_cloture = True

    def projet_de(self, obj):
        return obj.rapport.projet

    def projet_de_donnees(self, data):
        return data["rapport"].projet


# ====================================================================== Publications
class PublicationSerializer(serializers.ModelSerializer):
    type_libelle = serializers.CharField(source="get_type_publication_display", read_only=True)
    statut_libelle = serializers.CharField(source="get_statut_display", read_only=True)
    projet_reference = serializers.CharField(source="projet.reference", read_only=True, default=None)

    class Meta:
        model = PublicationScientifique
        fields = ["id", "projet", "projet_reference", "titre", "type_publication", "type_libelle", "auteurs", "support", "references", "doi", "url", "statut",
                  "statut_libelle", "date_soumission", "date_publication", "document"]
        read_only_fields = ["statut"]


class PublicationViewSet(AuditMixin, viewsets.ModelViewSet):
    serializer_class = PublicationSerializer
    permission_classes = [Acces]

    def get_queryset(self):
        qs = PublicationScientifique.objects.select_related("projet")
        p = self.request.query_params
        if intervenant_seul(self.request.user):
            qs = qs.filter(projet__in=_mes_projets(ProjetRecherche.objects.all(), self.request.user))
        if p.get("statut"):
            qs = qs.filter(statut=p["statut"])
        if p.get("projet"):
            qs = qs.filter(projet_id=p["projet"])
        if p.get("search"):
            qs = qs.filter(Q(titre__icontains=p["search"]) | Q(auteurs__icontains=p["search"]) | Q(support__icontains=p["search"]))
        return qs

    def _controle(self, projet):
        if projet is not None:
            _peut_contribuer(self.request, projet)
        else:
            _exiger(self.request, 2)

    def perform_create(self, serializer):
        self._controle(serializer.validated_data.get("projet"))
        serializer.save(statut="EN_REDACTION")

    def perform_update(self, serializer):
        self._controle(serializer.instance.projet)
        if serializer.instance.statut == "PUBLIEE" and set(serializer.validated_data) - {"document", "url", "doi", "references"}:
            raise ValidationError({"detail": "Publication publiée : seules les références bibliographiques se complètent."})
        serializer.save()

    def perform_destroy(self, instance):
        self._controle(instance.projet)
        if instance.statut == "PUBLIEE":
            raise ValidationError({"detail": "Une publication publiée ne se supprime pas."})
        instance.delete()

    @action(detail=True, methods=["post"])
    def statut(self, request, pk=None):
        pub = self.get_object()
        self._controle(pub.projet)
        d = request.data.get("date")
        jour = serializers.DateField().to_internal_value(d) if d else None
        services.changer_statut_publication(pub, request.data.get("statut"), jour)
        journaliser(request, "UPDATE", pub, changements={"statut": pub.statut})
        return Response(self.get_serializer(pub).data)


# ====================================================================== Tableau et références
class TableauView(APIView):
    permission_classes = [Acces]

    def get(self, request):
        if _niv(request) < 1:
            raise PermissionDenied("Tableau de bord réservé au service Recherche.")
        a = request.query_params.get("annee")
        return Response(services.tableau_de_bord(int(a) if a else None))


class ReferencesView(APIView):
    permission_classes = [Acces]

    def get(self, request):
        from analytique.models import ProjetFinance
        from core.models import Direction
        from dfir_formateurs.models import FormateurDFIR
        from dfir_participants.models import EntrepriseDFIR
        from dfir_socle.models import Referentiel

        niv = _niv(request)
        base = {"niveau": niv, "intervenant_id": getattr(getattr(request.user, "formateur_dfir", None), "pk", None)}
        if niv < 1:
            return Response({**base, "domaines": [], "intervenants": [], "entreprises": [], "directions": [], "projets_finances": [], "projets": []})
        return Response({
            **base,
            "domaines": [{"id": r.pk, "libelle": r.libelle} for r in Referentiel.objects.filter(type_referentiel="DOMAINE_RECHERCHE", actif=True)],
            "intervenants": [{"id": f.pk, "nom": f.nom_complet, "type": f.type_intervenant, "specialite": f.specialite} for f in FormateurDFIR.objects.filter(actif=True).select_related("user")],
            "entreprises": [{"id": e.pk, "nom": e.nom} for e in EntrepriseDFIR.objects.filter(actif=True)],
            "directions": [{"id": d.pk, "nom": d.nom} for d in Direction.objects.all()],
            "projets_finances": [{"id": p.pk, "code": p.code, "intitule": p.intitule} for p in ProjetFinance.objects.exclude(statut="CLOTURE")],
            "projets": [{"id": p.pk, "reference": p.reference, "titre": p.titre} for p in ProjetRecherche.objects.exclude(statut__in=("REJETE",))],
        })
