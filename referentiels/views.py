from django.db.models import Q
from django.utils import timezone
from rest_framework import status, viewsets
from rest_framework.decorators import action
from rest_framework.response import Response

from comptabilite_ecritures.models import CompteComptable, JournalComptable
from workflow.audit import AuditMixin, journaliser

from .models import Devise, ExerciceBudgetaire, Parametre, TauxChange, Tiers
from .permissions import LectureFinance, LectureFinanceEcritureComptable, LectureFinanceEcritureEncadrement
from .serializers import (
    CompteSerializer, DeviseSerializer, ExerciceSerializer, JournalComptableSerializer,
    ParametreSerializer, TauxChangeSerializer, TiersSerializer,
)
from .sync import synchroniser_tiers


class ExerciceViewSet(AuditMixin, viewsets.ModelViewSet):
    queryset = ExerciceBudgetaire.objects.all()
    serializer_class = ExerciceSerializer
    permission_classes = [LectureFinance]

    def destroy(self, request, *args, **kwargs):
        ex = self.get_object()
        if ex.statut != "PREPARATION":
            return Response({"detail": "Seul un exercice en préparation peut être supprimé."}, status=400)
        return super().destroy(request, *args, **kwargs)

    def _transition(self, request, autorises, cible, action_audit, libelle):
        ex = self.get_object()
        if ex.statut not in autorises:
            return Response({"detail": f"Impossible : l'exercice est {ex.get_statut_display().lower()}."}, status=400)
        avant = ex.statut
        ex.statut = cible
        if cible in ("CLOS", "VERROUILLE"):
            ex.date_cloture, ex.cloture_par = timezone.now(), request.user
        else:
            ex.date_cloture, ex.cloture_par = None, None
        ex.save()
        journaliser(request, action_audit, ex, changements={"statut": {"avant": avant, "apres": cible}})
        return Response(self.get_serializer(ex).data)

    @action(detail=True, methods=["post"])
    def ouvrir(self, request, pk=None):
        return self._transition(request, ("PREPARATION", "CLOS"), "OUVERT", "OPEN", "ouvert")

    @action(detail=True, methods=["post"])
    def cloturer(self, request, pk=None):
        return self._transition(request, ("OUVERT",), "CLOS", "CLOSE", "clos")

    @action(detail=True, methods=["post"])
    def verrouiller(self, request, pk=None):
        return self._transition(request, ("CLOS",), "VERROUILLE", "LOCK", "verrouillé")

    @action(detail=True, methods=["post"], url_path="definir-courant")
    def definir_courant(self, request, pk=None):
        ex = self.get_object()
        ex.est_courant = True
        ex.save()
        journaliser(request, "UPDATE", ex, changements={"est_courant": True})
        return Response(self.get_serializer(ex).data)


class DeviseViewSet(AuditMixin, viewsets.ModelViewSet):
    queryset = Devise.objects.all()
    serializer_class = DeviseSerializer
    permission_classes = [LectureFinance]


class TauxChangeViewSet(AuditMixin, viewsets.ModelViewSet):
    queryset = TauxChange.objects.select_related("devise")
    serializer_class = TauxChangeSerializer
    permission_classes = [LectureFinance]

    def get_queryset(self):
        qs = super().get_queryset()
        d = self.request.query_params.get("devise")
        return qs.filter(devise_id=d) if d else qs


class TiersViewSet(AuditMixin, viewsets.ModelViewSet):
    queryset = Tiers.objects.select_related("compte_collectif")
    serializer_class = TiersSerializer
    permission_classes = [LectureFinanceEcritureEncadrement]

    def get_queryset(self):
        qs = super().get_queryset()
        p = self.request.query_params
        if p.get("type"):
            t = p["type"]
            qs = qs.filter(type_tiers__in=[t, "FOURNISSEUR_CLIENT"]) if t in ("FOURNISSEUR", "CLIENT") else qs.filter(type_tiers=t)
        if p.get("actif") in ("true", "false"):
            qs = qs.filter(actif=(p["actif"] == "true"))
        if p.get("search"):
            s = p["search"]
            qs = qs.filter(Q(raison_sociale__icontains=s) | Q(code__icontains=s) | Q(sigle__icontains=s) | Q(ncc__icontains=s) | Q(email__icontains=s))
        return qs

    @action(detail=False, methods=["post"])
    def synchroniser(self, request):
        bilan = synchroniser_tiers()
        journaliser(request, "SYNC", modele="referentiels.Tiers", objet_repr="Synchronisation des tiers", changements=bilan)
        return Response(bilan)


class ParametreViewSet(AuditMixin, viewsets.ModelViewSet):
    queryset = Parametre.objects.all()
    serializer_class = ParametreSerializer
    permission_classes = [LectureFinance]

    def perform_create(self, serializer):
        serializer.save(modifie_par=self.request.user)
        journaliser(self.request, "CREATE", serializer.instance, changements={"valeur": serializer.instance.valeur})

    def perform_update(self, serializer):
        avant = serializer.instance.valeur
        serializer.save(modifie_par=self.request.user)
        journaliser(self.request, "UPDATE", serializer.instance, changements={"valeur": {"avant": avant, "apres": serializer.instance.valeur}})


class PlanComptableViewSet(AuditMixin, viewsets.ModelViewSet):
    """Plan comptable SYSCOHADA (comptabilite_ecritures.CompteComptable)."""

    queryset = CompteComptable.objects.all()
    serializer_class = CompteSerializer
    permission_classes = [LectureFinanceEcritureComptable]

    def get_queryset(self):
        qs = super().get_queryset()
        p = self.request.query_params
        if p.get("classe"):
            qs = qs.filter(numero__startswith=p["classe"])
        if p.get("search"):
            qs = qs.filter(Q(numero__startswith=p["search"]) | Q(intitule__icontains=p["search"]))
        return qs


class JournauxComptablesViewSet(AuditMixin, viewsets.ModelViewSet):
    queryset = JournalComptable.objects.all()
    serializer_class = JournalComptableSerializer
    permission_classes = [LectureFinanceEcritureComptable]
