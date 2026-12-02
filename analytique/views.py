from decimal import Decimal

from django.db.models import Q
from rest_framework import permissions, serializers, viewsets
from rest_framework.decorators import action
from rest_framework.exceptions import PermissionDenied, ValidationError
from rest_framework.response import Response
from rest_framework.views import APIView

from expenses.models import DossierDepense
from referentiels.models import ExerciceBudgetaire
from referentiels.permissions import est_encadrement_finance, est_membre_finance
from workflow.audit import AuditMixin, journaliser

from . import exports, services
from .models import (
    AffectationAnalytique, CentreCout, ComposantCout, Convention, CoutStandard, LigneBudgetProjet, PartenaireFinancier, PieceProjet, ProjetFinance, TrancheFinancement,
)


def exercice_demande(request):
    eid = request.query_params.get("exercice")
    qs = ExerciceBudgetaire.objects.all()
    ex = qs.filter(pk=eid).first() if eid else (qs.filter(est_courant=True).first() or qs.first())
    if ex is None:
        raise ValidationError({"detail": "Aucun exercice."})
    return ex


class FinanceLecture(permissions.BasePermission):
    """Lecture : pôle financier. Écriture : encadrement du pôle financier."""

    def has_permission(self, request, view):
        if request.method in permissions.SAFE_METHODS:
            return est_membre_finance(request.user)
        return est_encadrement_finance(request.user)


class ProjetAcces(permissions.BasePermission):
    """Le responsable d'un projet le consulte ; le pôle financier gère tous les projets."""

    def has_permission(self, request, view):
        u = request.user
        if not (u and u.is_authenticated):
            return False
        if request.method in permissions.SAFE_METHODS:
            return True  # la liste est filtrée sur les projets dont l'utilisateur est responsable (get_queryset)
        return est_encadrement_finance(u)


def nom(u):
    return (u.get_full_name() or u.username) if u else None


# ---------------------------------------------------------------- Serializers
class CentreSerializer(serializers.ModelSerializer):
    type_libelle = serializers.CharField(source="get_type_centre_display", read_only=True)
    direction_nom = serializers.CharField(source="direction.nom", read_only=True, default=None)
    laboratoire_nom = serializers.CharField(source="laboratoire.nom", read_only=True, default=None)
    cles = serializers.SerializerMethodField()

    class Meta:
        model = CentreCout
        fields = ["id", "code", "libelle", "type_centre", "type_libelle", "principal", "direction", "direction_nom", "laboratoire", "laboratoire_nom", "centre_defaut", "actif", "cles"]

    def get_cles(self, o):
        return [{"centre_cible": k.centre_cible_id, "centre_cible_libelle": k.centre_cible.libelle, "pourcentage": k.pourcentage, "base": k.base} for k in o.cles.select_related("centre_cible")]

    def validate(self, attrs):
        if attrs.get("centre_defaut") and attrs.get("direction"):
            autre = CentreCout.objects.filter(direction=attrs["direction"], centre_defaut=True).exclude(pk=getattr(self.instance, "pk", None))
            if autre.exists():
                raise serializers.ValidationError("Cette direction a déjà un centre par défaut.")
        return attrs


class PartenaireSerializer(serializers.ModelSerializer):
    type_libelle = serializers.CharField(source="get_type_partenaire_display", read_only=True)
    nb_conventions = serializers.IntegerField(source="conventions.count", read_only=True)

    class Meta:
        model = PartenaireFinancier
        fields = ["id", "nom", "sigle", "type_partenaire", "type_libelle", "tiers", "pays", "contact", "email", "actif", "nb_conventions"]


class TrancheSerializer(serializers.ModelSerializer):
    statut_libelle = serializers.CharField(source="get_statut_display", read_only=True)

    class Meta:
        model = TrancheFinancement
        fields = ["id", "convention", "numero", "montant_prevu", "date_prevue", "condition", "statut", "statut_libelle", "date_appel", "date_reception", "montant_recu", "reference_reception"]
        read_only_fields = ["id", "numero", "statut", "date_appel", "date_reception", "montant_recu", "reference_reception"]

    def validate(self, attrs):
        conv = attrs.get("convention") or self.instance.convention
        services.verifier_tranches(conv, attrs.get("montant_prevu", getattr(self.instance, "montant_prevu", 0)), self.instance)
        return attrs

    def create(self, data):
        data["numero"] = (data["convention"].tranches.order_by("-numero").values_list("numero", flat=True).first() or 0) + 1
        return super().create(data)


class ConventionSerializer(serializers.ModelSerializer):
    partenaire_nom = serializers.CharField(source="partenaire.nom", read_only=True)
    statut_libelle = serializers.CharField(source="get_statut_display", read_only=True)
    tranches = TrancheSerializer(many=True, read_only=True)

    class Meta:
        model = Convention
        fields = ["id", "projet", "partenaire", "partenaire_nom", "reference", "objet", "date_signature", "date_fin", "montant", "devise_origine", "taux_frais_gestion", "conditions", "statut",
                  "statut_libelle", "tranches"]


class LigneBudgetSerializer(serializers.ModelSerializer):
    categorie_libelle = serializers.CharField(source="get_categorie_display", read_only=True)

    class Meta:
        model = LigneBudgetProjet
        fields = ["id", "projet", "categorie", "categorie_libelle", "libelle", "montant_prevu", "convention"]


class PieceSerializer(serializers.ModelSerializer):
    type_libelle = serializers.CharField(source="get_type_piece_display", read_only=True)
    ajoute_par_nom = serializers.SerializerMethodField()

    class Meta:
        model = PieceProjet
        fields = ["id", "type_piece", "type_libelle", "libelle", "fichier", "ajoute_par_nom", "ajoute_le"]

    def get_ajoute_par_nom(self, o):
        return nom(o.ajoute_par)


class ProjetSerializer(serializers.ModelSerializer):
    direction_nom = serializers.CharField(source="direction.nom", read_only=True)
    responsable_nom = serializers.SerializerMethodField()
    statut_libelle = serializers.CharField(source="get_statut_display", read_only=True)
    synthese = serializers.SerializerMethodField()

    class Meta:
        model = ProjetFinance
        fields = ["id", "code", "intitule", "description", "direction", "direction_nom", "responsable", "responsable_nom", "projet_operationnel", "centre", "date_debut", "date_fin", "statut",
                  "statut_libelle", "synthese"]
        read_only_fields = ["id", "code", "centre"]

    def get_responsable_nom(self, o):
        return nom(o.responsable)

    def get_synthese(self, o):
        r = services.rapport_projet(o)
        return {k: r[k] for k in ("financement", "recu", "budget", "engage", "paye", "taux_execution")} | {"alertes": len(r["alertes"])}


class CoutSerializer(serializers.ModelSerializer):
    class Meta:
        model = CoutStandard
        fields = ["id", "prestation", "exercice", "centre", "taux_frais_generaux", "commentaire"]


class ComposantSerializer(serializers.ModelSerializer):
    class Meta:
        model = ComposantCout
        fields = ["id", "cout", "type_composant", "libelle", "quantite", "cout_unitaire", "article", "immobilisation", "utilisations_annuelles"]


# ---------------------------------------------------------------- Vues
class CentreViewSet(AuditMixin, viewsets.ModelViewSet):
    queryset = CentreCout.objects.select_related("direction", "laboratoire")
    serializer_class = CentreSerializer
    permission_classes = [FinanceLecture]

    def destroy(self, request, *args, **kwargs):
        c = self.get_object()
        if c.affectations.exists() or hasattr(c, "projet"):
            raise ValidationError({"detail": "Ce centre est utilisé : désactivez-le plutôt."})
        return super().destroy(request, *args, **kwargs)

    @action(detail=True, methods=["post"])
    def cles(self, request, pk=None):
        c = self.get_object()
        cles = []
        for k in request.data.get("cles") or []:
            cible = CentreCout.objects.filter(pk=k.get("centre_cible")).first()
            if cible is None:
                raise ValidationError({"detail": "Centre cible introuvable."})
            cles.append({"centre_cible": cible, "pourcentage": Decimal(str(k.get("pourcentage") or 0)), "base": k.get("base", "")})
        services.definir_cles(c, cles)
        journaliser(request, "UPDATE", c, changements={"cles": len(cles)})
        return Response(self.get_serializer(c).data)


class PartenaireViewSet(AuditMixin, viewsets.ModelViewSet):
    queryset = PartenaireFinancier.objects.all()
    serializer_class = PartenaireSerializer
    permission_classes = [FinanceLecture]


class ProjetViewSet(AuditMixin, viewsets.ModelViewSet):
    queryset = ProjetFinance.objects.select_related("direction", "responsable")
    serializer_class = ProjetSerializer
    permission_classes = [ProjetAcces]
    http_method_names = ["get", "post", "patch", "head", "options"]

    def get_queryset(self):
        qs, u, p = super().get_queryset(), self.request.user, self.request.query_params
        if not est_membre_finance(u):
            qs = qs.filter(responsable=u)
        if p.get("statut"):
            qs = qs.filter(statut=p["statut"])
        if p.get("search"):
            qs = qs.filter(Q(intitule__icontains=p["search"]) | Q(code__icontains=p["search"]))
        return qs

    def create(self, request, *args, **kwargs):
        ser = self.get_serializer(data=request.data)
        ser.is_valid(raise_exception=True)
        p = services.creer_projet(request.user, **ser.validated_data)
        journaliser(request, "CREATE", p)
        return Response(self.get_serializer(p).data, status=201)

    @action(detail=True, methods=["get"])
    def rapport(self, request, pk=None):
        p = self.get_object()
        r = services.rapport_projet(p)
        fmt = request.query_params.get("fmt")
        if fmt == "pdf":
            return exports.reponse(exports.rapport_projet_pdf(p, r), f"rapport-financier-{p.code}.pdf", "application/pdf")
        if fmt == "xlsx":
            return exports.reponse(exports.rapport_projet_xlsx(p, r), f"rapport-financier-{p.code}.xlsx", exports.XLSX)
        return Response({**r, "conventions_detail": ConventionSerializer(p.conventions.select_related("partenaire").prefetch_related("tranches"), many=True).data,
                         "lignes_budget": LigneBudgetSerializer(p.lignes_budget.all(), many=True).data, "pieces": PieceSerializer(p.pieces.all(), many=True, context={"request": request}).data})

    @action(detail=True, methods=["post"])
    def pieces(self, request, pk=None):
        p = self.get_object()
        f = request.FILES.get("fichier")
        if f is None:
            raise ValidationError({"fichier": "Joignez un fichier."})
        if f.size > 20 * 1024 * 1024:
            raise ValidationError({"fichier": "Fichier trop volumineux (20 Mo maximum)."})
        piece = PieceProjet.objects.create(projet=p, fichier=f, type_piece=request.data.get("type_piece", "AUTRE"), libelle=request.data.get("libelle") or f.name[:200], ajoute_par=request.user)
        return Response(PieceSerializer(piece, context={"request": request}).data, status=201)


class ConventionViewSet(AuditMixin, viewsets.ModelViewSet):
    queryset = Convention.objects.select_related("partenaire").prefetch_related("tranches")
    serializer_class = ConventionSerializer
    permission_classes = [FinanceLecture]

    def get_queryset(self):
        qs = super().get_queryset()
        if self.request.query_params.get("projet"):
            qs = qs.filter(projet_id=self.request.query_params["projet"])
        return qs

    def perform_update(self, serializer):
        c = serializer.instance
        nouveau = serializer.validated_data.get("montant", c.montant)
        prevu = sum((t.montant_prevu for t in c.tranches.exclude(statut="ANNULEE")), Decimal("0"))
        if nouveau < prevu:
            raise ValidationError({"montant": "Le montant est inférieur au total des tranches prévues."})
        super().perform_update(serializer)


class TrancheViewSet(AuditMixin, viewsets.ModelViewSet):
    queryset = TrancheFinancement.objects.select_related("convention")
    serializer_class = TrancheSerializer
    permission_classes = [FinanceLecture]

    @action(detail=True, methods=["post"])
    def appeler(self, request, pk=None):
        t = services.appeler_tranche(self.get_object())
        journaliser(request, "UPDATE", t, changements={"statut": t.statut})
        return Response(self.get_serializer(t).data)

    @action(detail=True, methods=["post"])
    def recevoir(self, request, pk=None):
        from datetime import date

        d = request.data
        t = services.recevoir_tranche(self.get_object(), d.get("montant_recu") or self.get_object().montant_prevu, date.fromisoformat(d["date_reception"]) if d.get("date_reception") else None,
                                      d.get("reference_reception", ""))
        journaliser(request, "UPDATE", t, changements={"statut": t.statut, "montant": str(t.montant_recu)})
        return Response(self.get_serializer(t).data)


class LigneBudgetViewSet(AuditMixin, viewsets.ModelViewSet):
    queryset = LigneBudgetProjet.objects.all()
    serializer_class = LigneBudgetSerializer
    permission_classes = [FinanceLecture]

    def get_queryset(self):
        qs = super().get_queryset()
        if self.request.query_params.get("projet"):
            qs = qs.filter(projet_id=self.request.query_params["projet"])
        return qs

    def destroy(self, request, *args, **kwargs):
        if self.get_object().affectations.exists():
            raise ValidationError({"detail": "Des dépenses sont rattachées à cette ligne."})
        return super().destroy(request, *args, **kwargs)


class AffectationView(APIView):
    """GET ?dossier= : affectations d'un dossier de dépense ; GET sans paramètre : dossiers réalisés à affecter. POST : remplace les affectations d'un dossier."""

    permission_classes = [FinanceLecture]

    def get(self, request):
        p = request.query_params
        if p.get("dossier"):
            d = DossierDepense.objects.filter(pk=p["dossier"]).first()
            if d is None:
                raise ValidationError({"detail": "Dossier introuvable."})
            return Response([{"id": a.pk, "centre": a.centre_id, "centre_libelle": a.centre.libelle, "projet": a.projet_id, "projet_code": a.projet.code if a.projet else None,
                              "ligne_projet": a.ligne_projet_id, "pourcentage": a.pourcentage, "eligible": a.eligible, "motif_ineligibilite": a.motif_ineligibilite}
                             for a in d.affectations_analytiques.select_related("centre", "projet")])
        ex = exercice_demande(request)
        qs = DossierDepense.objects.filter(exercice=ex, statut__in=services.DEPENSES_ENGAGEES).select_related("direction", "fournisseur").prefetch_related("affectations_analytiques__centre",
                                                                                                                                                       "affectations_analytiques__projet")
        if p.get("a_affecter") == "1":
            qs = qs.filter(affectations_analytiques__isnull=True)
        if p.get("search"):
            qs = qs.filter(Q(objet__icontains=p["search"]) | Q(numero__icontains=p["search"]))
        rows = []
        for d in qs.order_by("-created_at")[:300]:
            affs = list(d.affectations_analytiques.all())
            rows.append({"id": d.pk, "numero": d.numero, "objet": d.objet, "direction": d.direction.nom, "statut": d.get_statut_display(), "type": d.get_type_depense_display(),
                         "montant": d.montant_liquide or d.montant_engage or d.montant_estime, "fournisseur": d.fournisseur.raison_sociale if d.fournisseur else None,
                         "affectations": [{"centre": a.centre.libelle, "projet": a.projet.code if a.projet else None, "pourcentage": a.pourcentage, "eligible": a.eligible} for a in affs]})
        return Response(rows)

    def post(self, request):
        d = DossierDepense.objects.filter(pk=request.data.get("dossier")).first()
        if d is None:
            raise ValidationError({"detail": "Dossier introuvable."})
        reps = []
        for r in request.data.get("repartitions") or []:
            reps.append({"centre": CentreCout.objects.filter(pk=r.get("centre")).first() if r.get("centre") else None,
                         "projet": ProjetFinance.objects.filter(pk=r.get("projet")).first() if r.get("projet") else None,
                         "ligne_projet": LigneBudgetProjet.objects.filter(pk=r.get("ligne_projet")).first() if r.get("ligne_projet") else None,
                         "pourcentage": Decimal(str(r.get("pourcentage") or 0)), "eligible": r.get("eligible", True), "motif_ineligibilite": r.get("motif_ineligibilite", "")})
        affs = services.affecter_depense(request.user, d, reps)
        journaliser(request, "UPDATE", d, changements={"affectations": len(affs)})
        return Response({"affectations": len(affs), "ineligibles": [a.motif_ineligibilite for a in affs if not a.eligible]})


class CoutViewSet(AuditMixin, viewsets.ModelViewSet):
    queryset = CoutStandard.objects.select_related("prestation", "centre", "exercice")
    serializer_class = CoutSerializer
    permission_classes = [FinanceLecture]

    def get_queryset(self):
        qs = super().get_queryset()
        if self.request.query_params.get("exercice"):
            qs = qs.filter(exercice_id=self.request.query_params["exercice"])
        return qs

    def list(self, request, *args, **kwargs):
        return Response([services.analyse_prestation(c) for c in self.get_queryset()])

    def retrieve(self, request, *args, **kwargs):
        return Response(services.analyse_prestation(self.get_object()))

    def perform_create(self, serializer):
        serializer.save(mis_a_jour_par=self.request.user)


class ComposantViewSet(AuditMixin, viewsets.ModelViewSet):
    queryset = ComposantCout.objects.all()
    serializer_class = ComposantSerializer
    permission_classes = [FinanceLecture]

    def perform_create(self, serializer):
        if serializer.validated_data.get("quantite", 1) <= 0:
            raise ValidationError({"quantite": "Quantité invalide."})
        serializer.save()


class AnalytiqueView(APIView):
    """Résultat analytique par centre (JSON ou Excel)."""

    permission_classes = [FinanceLecture]

    def get(self, request):
        ex = exercice_demande(request)
        r = services.resultat_analytique(ex)
        if request.query_params.get("fmt") == "xlsx":
            return exports.reponse(exports.analytique_xlsx(r, ex), f"resultat-analytique-{ex.code}.xlsx", exports.XLSX)
        return Response(r)


class DashboardView(APIView):
    permission_classes = [FinanceLecture]

    def get(self, request):
        return Response(services.tableau_bord(exercice_demande(request)))


class SeedCentresView(APIView):
    permission_classes = [FinanceLecture]

    def post(self, request):
        n = services.seed_centres()
        return Response({"crees": n})
