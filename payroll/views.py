from decimal import Decimal

from django.db.models import Q
from rest_framework import serializers, viewsets
from rest_framework.decorators import action
from rest_framework.exceptions import ValidationError
from rest_framework.response import Response
from rest_framework.views import APIView

from referentiels.models import ExerciceBudgetaire
from workflow.audit import AuditMixin, journaliser

from . import exports, services
from .models import AgentPaie, AvancePersonnel, EffectifBudgetaire, PeriodePaie, RubriquePaie, SimulationMasse
from .permissions import PaieAgregats, PaieDetail


def exercice_demande(request):
    eid = request.query_params.get("exercice") or request.data.get("exercice") if hasattr(request, "data") else request.query_params.get("exercice")
    qs = ExerciceBudgetaire.objects.all()
    ex = qs.filter(pk=eid).first() if eid else (qs.filter(est_courant=True).first() or qs.first())
    if ex is None:
        raise ValidationError({"detail": "Aucun exercice."})
    return ex


def nom(u):
    return (u.get_full_name() or u.username) if u else None


class RubriqueSerializer(serializers.ModelSerializer):
    nature_libelle = serializers.CharField(source="get_nature_display", read_only=True)
    compte_numero = serializers.CharField(source="compte.numero", read_only=True, default=None)

    class Meta:
        model = RubriquePaie
        fields = ["id", "code", "libelle", "nature", "nature_libelle", "compte", "compte_numero", "actif"]


class AgentSerializer(serializers.ModelSerializer):
    direction_nom = serializers.CharField(source="direction.nom", read_only=True, default=None)
    statut_libelle = serializers.CharField(source="get_statut_display", read_only=True)

    class Meta:
        model = AgentPaie
        fields = ["id", "matricule", "nom", "direction", "direction_nom", "emploi", "categorie", "statut", "statut_libelle", "date_entree", "date_sortie", "salaire_base"]


class EffectifSerializer(serializers.ModelSerializer):
    direction_nom = serializers.CharField(source="direction.nom", read_only=True)

    class Meta:
        model = EffectifBudgetaire
        fields = ["id", "exercice", "direction", "direction_nom", "emploi", "categorie", "effectif", "cout_mensuel_moyen"]


class PeriodeSerializer(serializers.ModelSerializer):
    statut_libelle = serializers.CharField(source="get_statut_display", read_only=True)
    code = serializers.CharField(read_only=True)
    libelle = serializers.SerializerMethodField()
    masse = serializers.SerializerMethodField()
    importee_par_nom = serializers.SerializerMethodField()
    validee_par_nom = serializers.SerializerMethodField()

    class Meta:
        model = PeriodePaie
        fields = ["id", "exercice", "mois", "code", "libelle", "statut", "statut_libelle", "importee_par_nom", "importee_le", "validee_par_nom", "validee_le", "rapport_import", "imputation", "masse"]

    def get_libelle(self, o):
        return f"{services.MOIS[o.mois].capitalize()} {o.exercice.date_debut.year}"

    def get_masse(self, o):
        return services.masse_periode(o)

    def get_importee_par_nom(self, o):
        return nom(o.importee_par)

    def get_validee_par_nom(self, o):
        return nom(o.validee_par)


class AvanceSerializer(serializers.ModelSerializer):
    agent_nom = serializers.CharField(source="agent.nom", read_only=True)
    agent_matricule = serializers.CharField(source="agent.matricule", read_only=True)
    statut_libelle = serializers.CharField(source="get_statut_display", read_only=True)
    saisie_par_nom = serializers.SerializerMethodField()
    situation = serializers.SerializerMethodField()

    class Meta:
        model = AvancePersonnel
        fields = ["id", "numero", "agent", "agent_nom", "agent_matricule", "montant", "motif", "nombre_echeances", "date_demande", "statut", "statut_libelle", "autorisee_le", "saisie_par_nom", "situation"]

    def get_saisie_par_nom(self, o):
        return nom(o.saisie_par)

    def get_situation(self, o):
        cache = self.context.setdefault("_sit", services.situation_avances())
        return cache.get(o.pk)


class SimulationSerializer(serializers.ModelSerializer):
    cree_par_nom = serializers.SerializerMethodField()

    class Meta:
        model = SimulationMasse
        fields = ["id", "exercice", "libelle", "hypotheses", "resultat", "retenue", "cree_par_nom", "cree_le"]

    def get_cree_par_nom(self, o):
        return nom(o.cree_par)


class RubriqueViewSet(AuditMixin, viewsets.ModelViewSet):
    queryset = RubriquePaie.objects.select_related("compte")
    serializer_class = RubriqueSerializer

    def get_permissions(self):
        return [PaieAgregats()] if self.request.method in ("GET", "HEAD", "OPTIONS") else [PaieDetail()]

    def destroy(self, request, *args, **kwargs):
        if self.get_object().lignes.exists():
            raise ValidationError({"detail": "Cette rubrique est utilisée : désactivez-la plutôt."})
        return super().destroy(request, *args, **kwargs)


class AgentViewSet(AuditMixin, viewsets.ModelViewSet):
    """Dossiers de paie des agents : données personnelles, accès réservé à l'encadrement du pôle financier."""

    queryset = AgentPaie.objects.select_related("direction")
    serializer_class = AgentSerializer
    permission_classes = [PaieDetail]
    http_method_names = ["get", "post", "patch", "head", "options"]

    def get_queryset(self):
        qs, p = super().get_queryset(), self.request.query_params
        if p.get("search"):
            qs = qs.filter(Q(nom__icontains=p["search"]) | Q(matricule__icontains=p["search"]))
        for k, c in (("direction", "direction_id"), ("statut", "statut")):
            if p.get(k):
                qs = qs.filter(**{c: p[k]})
        return qs

    def list(self, request, *args, **kwargs):
        journaliser(request, "VIEW", modele="payroll.AgentPaie", objet_id="liste", objet_repr="Consultation de la liste des agents (paie)")
        return super().list(request, *args, **kwargs)


class EffectifViewSet(AuditMixin, viewsets.ModelViewSet):
    queryset = EffectifBudgetaire.objects.select_related("direction")
    serializer_class = EffectifSerializer

    def get_permissions(self):
        return [PaieAgregats()] if self.request.method in ("GET", "HEAD", "OPTIONS") else [PaieDetail()]

    def get_queryset(self):
        qs = super().get_queryset()
        if self.request.query_params.get("exercice"):
            qs = qs.filter(exercice_id=self.request.query_params["exercice"])
        return qs


class PeriodeViewSet(viewsets.ReadOnlyModelViewSet):
    queryset = PeriodePaie.objects.select_related("exercice", "importee_par", "validee_par")
    serializer_class = PeriodeSerializer
    permission_classes = [PaieAgregats]

    def get_queryset(self):
        qs = super().get_queryset()
        if self.request.query_params.get("exercice"):
            qs = qs.filter(exercice_id=self.request.query_params["exercice"])
        return qs

    @action(detail=False, methods=["post"], permission_classes=[PaieDetail])
    def importer(self, request):
        f = request.FILES.get("fichier")
        if f is None:
            raise ValidationError({"fichier": "Joignez le fichier exporté du logiciel de paie (CSV ou Excel)."})
        if f.size > 20 * 1024 * 1024:
            raise ValidationError({"fichier": "Fichier trop volumineux (20 Mo maximum)."})
        ex = ExerciceBudgetaire.objects.filter(pk=request.data.get("exercice")).first() or exercice_demande(request)
        p = services.importer_paie(request.user, ex, request.data.get("mois"), f, str(request.data.get("creer_agents", "true")).lower() in ("1", "true", "on"),
                                   str(request.data.get("remplacer", "")).lower() in ("1", "true", "on"))
        journaliser(request, "CREATE", p, changements={"mois": p.mois, "lignes": p.rapport_import.get("lignes")})
        return Response(self.get_serializer(p).data, status=201)

    @action(detail=True, methods=["post"], permission_classes=[PaieDetail])
    def valider(self, request, pk=None):
        p = services.valider_periode(self.get_object(), request.user)
        journaliser(request, "UPDATE", p, changements={"statut": p.statut})
        return Response(self.get_serializer(p).data)

    @action(detail=True, methods=["post"], permission_classes=[PaieDetail])
    def imputer(self, request, pk=None):
        p = services.imputer_budget(self.get_object(), request.user)
        journaliser(request, "UPDATE", p, changements={"statut": p.statut, "imputation": p.imputation})
        return Response(self.get_serializer(p).data)

    @action(detail=True, methods=["get"], permission_classes=[PaieDetail])
    def agents(self, request, pk=None):
        p = self.get_object()
        journaliser(request, "VIEW", p, changements={"consultation": "détail par agent"})
        rows = services.etat_agents(p)
        if request.query_params.get("fmt") == "xlsx":
            return exports.reponse_xlsx(exports.agents_xlsx(rows, p), f"paie-{p.code}-par-agent.xlsx")
        return Response(rows)


class AvanceViewSet(viewsets.ReadOnlyModelViewSet):
    queryset = AvancePersonnel.objects.select_related("agent", "saisie_par")
    serializer_class = AvanceSerializer
    permission_classes = [PaieDetail]

    def get_queryset(self):
        qs = super().get_queryset()
        if self.request.query_params.get("statut"):
            qs = qs.filter(statut=self.request.query_params["statut"])
        return qs

    @action(detail=False, methods=["post"])
    def demander(self, request):
        a = AgentPaie.objects.filter(pk=request.data.get("agent")).first()
        if a is None:
            raise ValidationError({"agent": "Agent introuvable."})
        av = services.demander_avance(request.user, a, request.data.get("montant") or 0, request.data.get("motif", ""), int(request.data.get("nombre_echeances") or 1), request)
        journaliser(request, "CREATE", av, changements={"montant": str(av.montant)})
        return Response(self.get_serializer(av).data, status=201)


class SimulationViewSet(viewsets.ReadOnlyModelViewSet):
    queryset = SimulationMasse.objects.select_related("cree_par")
    serializer_class = SimulationSerializer
    permission_classes = [PaieAgregats]

    def get_queryset(self):
        qs = super().get_queryset()
        if self.request.query_params.get("exercice"):
            qs = qs.filter(exercice_id=self.request.query_params["exercice"])
        return qs

    @action(detail=False, methods=["post"], permission_classes=[PaieDetail])
    def calculer(self, request):
        ex = ExerciceBudgetaire.objects.filter(pk=request.data.get("exercice")).first() or exercice_demande(request)
        return Response(services.jsonable(services.simuler(ex, request.data.get("hypotheses") or {})))

    @action(detail=False, methods=["post"], permission_classes=[PaieDetail])
    def enregistrer(self, request):
        ex = ExerciceBudgetaire.objects.filter(pk=request.data.get("exercice")).first() or exercice_demande(request)
        s = services.enregistrer_simulation(request.user, ex, request.data.get("libelle", ""), request.data.get("hypotheses") or {})
        journaliser(request, "CREATE", s)
        return Response(self.get_serializer(s).data, status=201)

    @action(detail=True, methods=["post"], permission_classes=[PaieDetail])
    def retenir(self, request, pk=None):
        s = services.retenir_simulation(self.get_object(), request.user)
        journaliser(request, "UPDATE", s, changements={"retenue": True})
        return Response(self.get_serializer(s).data)


class DashboardView(APIView):
    permission_classes = [PaieAgregats]

    def get(self, request):
        return Response(services.dashboard(exercice_demande(request)))


class EtatsView(APIView):
    permission_classes = [PaieAgregats]

    def get(self, request, etat):
        ex = exercice_demande(request)
        p = request.query_params
        if etat == "masse":
            from core.models import Direction

            d = services.synthese(ex, Direction.objects.filter(pk=p["direction"]).first() if p.get("direction") else None)
            if p.get("fmt") == "xlsx":
                return exports.reponse_xlsx(exports.masse_xlsx(d, ex), f"masse-salariale-{ex.code}.xlsx")
            return Response(d)
        if etat == "effectifs":
            return Response(services.effectifs(ex))
        if etat == "missions":
            return Response(services.missions(ex))
        raise ValidationError({"detail": "État inconnu."})


class ModeleImportView(APIView):
    """Modèle de fichier d'import (format large) avec les codes de rubriques actifs."""

    permission_classes = [PaieDetail]

    def get(self, request):
        return exports.reponse_xlsx(exports.modele_xlsx(list(RubriquePaie.objects.filter(actif=True))), "modele-import-paie.xlsx")
