from datetime import date

from django.db.models import Count, ProtectedError, Q, Sum
from django.db.models.functions import TruncMonth
from django.http import HttpResponse
from rest_framework import permissions, status, viewsets
from rest_framework.decorators import action
from rest_framework.response import Response
from rest_framework.views import APIView

from referentiels.models import ExerciceBudgetaire
from referentiels.permissions import est_admin_daaf, est_encadrement_finance, est_membre_finance
from workflow.audit import AuditMixin, journaliser

from . import exports, services
from .models import BudgetVersion, Dotation, LigneBudgetaire, MouvementExecution, PropositionBudgetaire, VirementCredit
from .permissions import BudgetLecture, PropositionPermission, est_agence_comptable, est_responsable
from .serializers import (
    DotationSerializer, LigneSerializer, MouvementSerializer, PropositionSerializer, VersionSerializer, VirementSerializer,
)


def exercice_demande(request):
    """Exercice du paramètre ?exercice=<id>, à défaut l'exercice courant."""
    eid = request.query_params.get("exercice")
    qs = ExerciceBudgetaire.objects.all()
    ex = qs.filter(pk=eid).first() if eid else (qs.filter(est_courant=True).first() or qs.first())
    return ex


class _ProtectedMixin:
    def destroy(self, request, *args, **kwargs):
        try:
            return super().destroy(request, *args, **kwargs)
        except ProtectedError:
            return Response({"detail": "Suppression impossible : cet élément est utilisé ailleurs (désactivez-le plutôt)."}, status=400)


class LigneViewSet(_ProtectedMixin, AuditMixin, viewsets.ModelViewSet):
    queryset = LigneBudgetaire.objects.select_related("direction", "service", "compte")
    serializer_class = LigneSerializer
    permission_classes = [BudgetLecture]

    def get_queryset(self):
        qs, p = super().get_queryset(), self.request.query_params
        for param, champ in (("exercice", "exercice_id"), ("direction", "direction_id"), ("nature", "nature")):
            if p.get(param):
                qs = qs.filter(**{champ: p[param]})
        if p.get("search"):
            qs = qs.filter(Q(libelle__icontains=p["search"]) | Q(code__icontains=p["search"]))
        return qs


class VersionViewSet(_ProtectedMixin, AuditMixin, viewsets.ModelViewSet):
    queryset = BudgetVersion.objects.select_related("exercice", "cree_par")
    serializer_class = VersionSerializer
    permission_classes = [BudgetLecture]
    http_method_names = ["get", "post", "patch", "delete", "head", "options"]

    def get_queryset(self):
        qs = super().get_queryset()
        if self.request.query_params.get("exercice"):
            qs = qs.filter(exercice_id=self.request.query_params["exercice"])
        return qs

    def create(self, request, *args, **kwargs):
        ser = self.get_serializer(data=request.data)
        ser.is_valid(raise_exception=True)
        d = ser.validated_data
        v = services.creer_version(d["exercice"], d.get("type_budget", "INITIAL"), request.user, d.get("libelle", ""), d.get("motif", ""))
        journaliser(request, "CREATE", v, changements={"type": v.type_budget, "numero": v.numero})
        return Response(self.get_serializer(v).data, status=status.HTTP_201_CREATED)

    def perform_update(self, serializer):
        if serializer.instance.statut != "BROUILLON":
            from rest_framework.exceptions import ValidationError
            raise ValidationError({"detail": "Seul un budget en brouillon est modifiable."})
        super().perform_update(serializer)

    def destroy(self, request, *args, **kwargs):
        v = self.get_object()
        if v.statut != "BROUILLON":
            return Response({"detail": "Seul un budget en brouillon peut être supprimé."}, status=400)
        return super().destroy(request, *args, **kwargs)

    @action(detail=True, methods=["post"])
    def soumettre(self, request, pk=None):
        v = services.soumettre_version(self.get_object(), request.user, request)
        v.refresh_from_db()
        return Response(self.get_serializer(v).data)


class DotationViewSet(AuditMixin, viewsets.ModelViewSet):
    queryset = Dotation.objects.select_related("ligne", "ligne__direction", "version")
    serializer_class = DotationSerializer
    permission_classes = [BudgetLecture]

    def get_queryset(self):
        qs = super().get_queryset()
        if self.request.query_params.get("version"):
            qs = qs.filter(version_id=self.request.query_params["version"])
        return qs

    def perform_destroy(self, instance):
        if instance.version.statut != "BROUILLON":
            from rest_framework.exceptions import ValidationError
            raise ValidationError({"detail": "Les dotations ne sont modifiables que sur un budget en brouillon."})
        super().perform_destroy(instance)


class PropositionViewSet(AuditMixin, viewsets.ModelViewSet):
    queryset = PropositionBudgetaire.objects.select_related("direction", "compte", "soumis_par")
    serializer_class = PropositionSerializer
    permission_classes = [PropositionPermission]

    def get_queryset(self):
        qs, u, p = super().get_queryset(), self.request.user, self.request.query_params
        if not est_membre_finance(u):
            qs = qs.filter(direction_id=u.profile.direction_id)
        if p.get("exercice"):
            qs = qs.filter(exercice_id=p["exercice"])
        if p.get("statut"):
            qs = qs.filter(statut=p["statut"])
        return qs

    def perform_create(self, serializer):
        u = self.request.user
        d = serializer.validated_data["direction"]
        if not est_membre_finance(u) and d.pk != u.profile.direction_id:
            from rest_framework.exceptions import PermissionDenied
            raise PermissionDenied("Vous ne pouvez soumettre que les besoins de votre propre direction.")
        serializer.save(soumis_par=u)
        journaliser(self.request, "CREATE", serializer.instance, changements={"montant": str(serializer.instance.montant_demande)})

    def _controle_modif(self, obj):
        u = self.request.user
        if obj.statut != "SOUMISE":
            return Response({"detail": "Une proposition déjà arbitrée ne peut plus être modifiée."}, status=400)
        if not (est_membre_finance(u) or (est_responsable(u) and obj.direction_id == u.profile.direction_id)):
            return Response({"detail": "Non autorisé."}, status=403)
        return None

    def destroy(self, request, *args, **kwargs):
        return self._controle_modif(self.get_object()) or super().destroy(request, *args, **kwargs)

    @action(detail=True, methods=["post"])
    def arbitrer(self, request, pk=None):
        if not est_admin_daaf(request.user):
            return Response({"detail": "L'arbitrage est réservé à la DAAF."}, status=403)
        p = self.get_object()
        if p.statut not in ("SOUMISE", "RETENUE", "AJUSTEE", "REJETEE"):
            return Response({"detail": "Cette proposition est déjà intégrée au budget."}, status=400)
        decision = request.data.get("decision")
        if decision not in ("RETENUE", "AJUSTEE", "REJETEE"):
            return Response({"detail": "Décision attendue : RETENUE, AJUSTEE ou REJETEE."}, status=400)
        montant = request.data.get("montant_arbitre")
        if decision == "AJUSTEE":
            try:
                montant = float(montant)
            except (TypeError, ValueError):
                return Response({"montant_arbitre": "Montant arbitré requis pour un ajustement."}, status=400)
            if montant < 0:
                return Response({"montant_arbitre": "Le montant arbitré ne peut pas être négatif."}, status=400)
        if decision == "REJETEE" and not (request.data.get("commentaire") or "").strip():
            return Response({"commentaire": "Un motif est obligatoire pour rejeter."}, status=400)
        p.statut, p.arbitre_par = decision, request.user
        p.montant_arbitre = montant if decision == "AJUSTEE" else (p.montant_demande if decision == "RETENUE" else None)
        p.commentaire_arbitrage = request.data.get("commentaire", "")
        p.save()
        journaliser(request, "VALIDATE" if decision != "REJETEE" else "REJECT", p, changements={"decision": decision, "montant_arbitre": str(p.montant_arbitre)})
        return Response(self.get_serializer(p).data)

    @action(detail=False, methods=["post"])
    def consolider(self, request):
        if not est_encadrement_finance(request.user):
            return Response({"detail": "La consolidation est réservée au pôle financier (Service financier, DAAF)."}, status=403)
        ex = exercice_demande(request)
        if ex is None:
            return Response({"detail": "Aucun exercice."}, status=400)
        version, n = services.consolider(ex, request.user)
        journaliser(request, "UPDATE", version, changements={"consolidation": n})
        return Response({"version": version.pk, "numero": version.numero, "propositions_integrees": n})


class VirementViewSet(AuditMixin, viewsets.ModelViewSet):
    queryset = VirementCredit.objects.select_related("ligne_source", "ligne_cible", "demandeur")
    serializer_class = VirementSerializer
    permission_classes = [BudgetLecture]
    http_method_names = ["get", "post", "head", "options"]

    def get_queryset(self):
        qs = super().get_queryset()
        if self.request.query_params.get("exercice"):
            qs = qs.filter(exercice_id=self.request.query_params["exercice"])
        if self.request.query_params.get("statut"):
            qs = qs.filter(statut=self.request.query_params["statut"])
        return qs

    def create(self, request, *args, **kwargs):
        ser = self.get_serializer(data=request.data)
        ser.is_valid(raise_exception=True)
        d = ser.validated_data
        v = services.demander_virement(d["exercice"], d["ligne_source"], d["ligne_cible"], d["montant"], d["motif"], request.user, request)
        v.refresh_from_db()
        return Response(self.get_serializer(v).data, status=status.HTTP_201_CREATED)


class MouvementPermission(permissions.BasePermission):
    def has_permission(self, request, view):
        u = request.user
        if request.method in permissions.SAFE_METHODS:
            return est_membre_finance(u)
        if est_encadrement_finance(u):
            return True
        return est_agence_comptable(u)  # l'Agence comptable communique les paiements


class MouvementViewSet(AuditMixin, viewsets.ModelViewSet):
    queryset = MouvementExecution.objects.select_related("ligne", "saisi_par")
    serializer_class = MouvementSerializer
    permission_classes = [MouvementPermission]
    http_method_names = ["get", "post", "delete", "head", "options"]

    def get_queryset(self):
        qs, p = super().get_queryset(), self.request.query_params
        for champ, f in (("ligne", "ligne_id"), ("exercice", "ligne__exercice_id"), ("type", "type_mouvement")):
            if p.get(champ):
                qs = qs.filter(**{f: p[champ]})
        return qs

    def perform_create(self, serializer):
        d = serializer.validated_data
        u = self.request.user
        if d["type_mouvement"] != "PAIEMENT" and not est_encadrement_finance(u):
            from rest_framework.exceptions import PermissionDenied
            raise PermissionDenied("Seule l'Agence comptable peut saisir les paiements ; les autres mouvements relèvent du pôle financier.")
        services.verifier_mouvement(d["ligne"], d["type_mouvement"], d["montant"], d["date_mouvement"])
        super().perform_create(serializer)
        serializer.instance.saisi_par = u
        serializer.instance.save(update_fields=["saisi_par"])
        services.synchroniser_kpi(d["ligne"].exercice)

    def perform_destroy(self, instance):
        u = self.request.user
        if instance.type_mouvement != "PAIEMENT" and not est_encadrement_finance(u):
            from rest_framework.exceptions import PermissionDenied
            raise PermissionDenied("Non autorisé.")
        ligne = instance.ligne
        from rest_framework.exceptions import ValidationError
        if ligne.exercice.statut != "OUVERT":
            raise ValidationError({"detail": "L'exercice n'est pas ouvert."})
        super().perform_destroy(instance)
        try:
            services.verifier_coherence(ligne)
        except ValidationError:
            instance.pk = None  # on rétablit le mouvement : la suppression est refusée
            instance.save()
            raise
        services.synchroniser_kpi(ligne.exercice)


def _filtrer(request, ex):
    qs = LigneBudgetaire.objects.filter(exercice=ex)
    p = request.query_params
    if p.get("direction"):
        qs = qs.filter(direction_id=p["direction"])
    if p.get("nature"):
        qs = qs.filter(nature=p["nature"])
    return qs


class ExercicesView(APIView):
    """Exercices proposés dans les écrans budget (lisibles aussi par les responsables de direction
    qui soumettent leurs besoins, contrairement au référentiel complet des exercices)."""

    permission_classes = [PropositionPermission]

    def get(self, request):
        return Response([{"id": e.id, "code": e.code, "libelle": e.libelle, "statut": e.statut, "statut_libelle": e.get_statut_display(),
                          "est_courant": e.est_courant, "date_debut": e.date_debut, "date_fin": e.date_fin} for e in ExerciceBudgetaire.objects.all()])


class SituationView(APIView):
    """Situation budgétaire : lignes, totaux, agrégats par direction et par nature."""

    permission_classes = [permissions.IsAuthenticated]

    def get(self, request):
        if not est_membre_finance(request.user):
            return Response({"detail": "Accès refusé."}, status=403)
        ex = exercice_demande(request)
        if ex is None:
            return Response({"exercice": None, "lignes": [], "totaux": None})
        lignes = services.situation_lignes(ex, _filtrer(request, ex))
        va = services.version_active(ex)
        par_dir = services.agreger(lignes, "direction_nom")
        return Response({
            "exercice": {"id": ex.id, "code": ex.code, "statut": ex.statut},
            "version_active": {"id": va.id, "numero": va.numero, "type": va.type_budget} if va else None,
            "lignes": lignes, "totaux": services.totaux(lignes),
            "par_direction": [{"direction": k, **v} for k, v in par_dir.items()],
            "par_nature": [{"nature": k, **v} for k, v in services.agreger(lignes, "nature").items()],
        })


class SituationExportView(APIView):
    permission_classes = [permissions.IsAuthenticated]

    def get(self, request):
        if not est_membre_finance(request.user):
            return Response({"detail": "Accès refusé."}, status=403)
        ex = exercice_demande(request)
        if ex is None:
            return Response({"detail": "Aucun exercice."}, status=400)
        fmt = request.query_params.get("fmt", "xlsx")  # "format" est réservé par DRF (négociation de contenu)
        lignes = services.situation_lignes(ex, _filtrer(request, ex))
        total = services.totaux(lignes)
        if fmt == "pdf":
            contenu, mime, ext = exports.situation_pdf(ex, lignes, total), "application/pdf", "pdf"
        elif fmt == "xlsx":
            contenu, mime, ext = exports.situation_xlsx(ex, lignes, total), "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet", "xlsx"
        else:
            return Response({"detail": "Format attendu : xlsx ou pdf."}, status=400)
        journaliser(request, "OTHER", modele="budget.Situation", objet_id=ex.pk, objet_repr=f"Export {ext} situation {ex.code}")
        rep = HttpResponse(contenu, content_type=mime)
        rep["Content-Disposition"] = f'attachment; filename="situation_budgetaire_{ex.code}.{ext}"'
        return rep


class DashboardView(APIView):
    """Tableau de bord budgétaire : totaux, taux, directions, lignes sous tension, préparation."""

    permission_classes = [permissions.IsAuthenticated]

    def get(self, request):
        if not est_membre_finance(request.user):
            return Response({"detail": "Accès refusé."}, status=403)
        ex = exercice_demande(request)
        if ex is None:
            return Response({"exercice": None})
        lignes = services.situation_lignes(ex)
        tendues = sorted([l for l in lignes if (l["taux_engagement"] or 0) >= 80], key=lambda l: -(l["taux_engagement"] or 0))[:8]
        props = PropositionBudgetaire.objects.filter(exercice=ex)
        agreg = props.values("statut").annotate(n=Count("id"), demande=Sum("montant_demande"))
        mensuel = (MouvementExecution.objects.filter(ligne__exercice=ex, type_mouvement="ENGAGEMENT")
                   .annotate(m=TruncMonth("date_mouvement")).values("m").annotate(t=Sum("montant")).order_by("m"))
        va = services.version_active(ex)
        encours = BudgetVersion.objects.filter(exercice=ex, statut__in=("BROUILLON", "EN_VALIDATION")).first()
        return Response({
            "exercice": {"id": ex.id, "code": ex.code, "statut": ex.statut, "statut_libelle": ex.get_statut_display()},
            "version_active": {"id": va.id, "numero": va.numero, "type": va.type_budget, "libelle": va.libelle} if va else None,
            "version_en_cours": {"id": encours.id, "numero": encours.numero, "statut": encours.statut, "statut_libelle": encours.get_statut_display()} if encours else None,
            "totaux": services.totaux(lignes), "nb_lignes": len(lignes),
            "par_direction": [{"direction": k, **v} for k, v in services.agreger(lignes, "direction_nom").items()],
            "par_nature": [{"nature": k, **v} for k, v in services.agreger(lignes, "nature").items()],
            "lignes_sous_tension": tendues,
            "propositions": {a["statut"]: {"nombre": a["n"], "montant_demande": a["demande"]} for a in agreg},
            "virements_en_attente": VirementCredit.objects.filter(exercice=ex, statut="EN_VALIDATION").count(),
            "engagements_mensuels": [{"mois": f"{m['m']:%Y-%m}", "montant": m["t"]} for m in mensuel if m["m"]],
        })
