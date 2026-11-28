from django.contrib.auth.models import User
from django.db.models import Q
from rest_framework import mixins, permissions, status, viewsets
from rest_framework.decorators import action
from rest_framework.pagination import LimitOffsetPagination
from rest_framework.response import Response
from rest_framework.views import APIView

from referentiels.permissions import LectureFinance, est_admin_daaf, est_membre_finance

from . import engine
from .audit import AuditMixin, journaliser
from .models import CircuitValidation, Delegation, InstanceValidation, JournalOperation
from .serializers import (
    CircuitSerializer, DelegationSerializer, InstanceSerializer, JournalSerializer, nom_utilisateur,
)


class Pagination(LimitOffsetPagination):
    default_limit = 50
    max_limit = 500


class CircuitViewSet(AuditMixin, viewsets.ModelViewSet):
    queryset = CircuitValidation.objects.prefetch_related("etapes")
    serializer_class = CircuitSerializer
    permission_classes = [LectureFinance]

    def destroy(self, request, *args, **kwargs):
        c = self.get_object()
        if c.instances.exists():
            return Response({"detail": "Ce circuit a déjà été utilisé : désactivez-le plutôt que de le supprimer."}, status=400)
        return super().destroy(request, *args, **kwargs)


class DelegationViewSet(AuditMixin, viewsets.ModelViewSet):
    queryset = Delegation.objects.select_related("delegant", "delegataire", "circuit")
    serializer_class = DelegationSerializer
    permission_classes = [permissions.IsAuthenticated]
    http_method_names = ["get", "post", "head", "options"]

    def get_queryset(self):
        qs = super().get_queryset()
        u = self.request.user
        if est_admin_daaf(u):
            return qs
        return qs.filter(Q(delegant=u) | Q(delegataire=u))

    def perform_create(self, serializer):
        serializer.save(created_by=self.request.user)
        journaliser(self.request, "CREATE", serializer.instance,
                    changements={"delegant": serializer.instance.delegant.username, "delegataire": serializer.instance.delegataire.username})

    @action(detail=True, methods=["post"])
    def revoquer(self, request, pk=None):
        d = self.get_object()
        if d.delegant_id != request.user.pk and not est_admin_daaf(request.user):
            return Response({"detail": "Seul le délégant peut révoquer."}, status=403)
        d.revoquee = True
        d.save(update_fields=["revoquee"])
        journaliser(request, "UPDATE", d, changements={"revoquee": True})
        return Response(self.get_serializer(d).data)


class InstanceViewSet(mixins.CreateModelMixin, mixins.ListModelMixin, mixins.RetrieveModelMixin, viewsets.GenericViewSet):
    queryset = InstanceValidation.objects.select_related("circuit", "demandeur").prefetch_related("actions")
    serializer_class = InstanceSerializer
    permission_classes = [permissions.IsAuthenticated]
    pagination_class = Pagination

    def get_queryset(self):
        qs = super().get_queryset()
        u, p = self.request.user, self.request.query_params
        if not est_membre_finance(u):
            qs = qs.filter(demandeur=u)
        if p.get("statut"):
            qs = qs.filter(statut=p["statut"])
        if p.get("circuit"):
            qs = qs.filter(circuit__code=p["circuit"])
        return qs

    def create(self, request, *args, **kwargs):
        ser = self.get_serializer(data=request.data)
        ser.is_valid(raise_exception=True)
        d = ser.validated_data
        try:
            inst = engine.demarrer(
                d["circuit"], objet_type=d["objet_type"], objet_id=d.get("objet_id"), objet_ref=d.get("objet_ref", ""),
                libelle=d.get("libelle", ""), montant=d.get("montant", 0), devise=d.get("devise", "XOF"),
                demandeur=request.user, request=request,
            )
        except engine.ValidationError as e:
            return Response({"detail": str(e)}, status=e.status)
        return Response(self.get_serializer(inst).data, status=status.HTTP_201_CREATED)

    def _decider(self, request, decision):
        inst = self.get_object()
        try:
            inst = engine.decider(inst, request.user, decision, request.data.get("commentaire", ""), request=request)
        except engine.ValidationError as e:
            return Response({"detail": str(e)}, status=e.status)
        return Response(self.get_serializer(inst).data)

    @action(detail=True, methods=["post"])
    def approuver(self, request, pk=None):
        return self._decider(request, "APPROUVE")

    @action(detail=True, methods=["post"])
    def rejeter(self, request, pk=None):
        return self._decider(request, "REJETE")

    @action(detail=False, methods=["get"], url_path="a-valider")
    def a_valider(self, request):
        return Response(self.get_serializer(engine.a_valider_par(request.user), many=True).data)


class JournalViewSet(viewsets.ReadOnlyModelViewSet):
    queryset = JournalOperation.objects.all()
    serializer_class = JournalSerializer
    permission_classes = [LectureFinance]
    pagination_class = Pagination

    def get_queryset(self):
        qs = super().get_queryset()
        p = self.request.query_params
        if p.get("action"):
            qs = qs.filter(action=p["action"])
        if p.get("modele"):
            qs = qs.filter(modele__icontains=p["modele"])
        if p.get("acteur"):
            qs = qs.filter(acteur_id=p["acteur"])
        if p.get("date_debut"):
            qs = qs.filter(created_at__date__gte=p["date_debut"])
        if p.get("date_fin"):
            qs = qs.filter(created_at__date__lte=p["date_fin"])
        if p.get("search"):
            qs = qs.filter(Q(objet_repr__icontains=p["search"]) | Q(acteur_nom__icontains=p["search"]))
        return qs


class HierarchieView(APIView):
    """Responsables hiérarchiques : liste des agents et de leur supérieur direct."""

    permission_classes = [LectureFinance]

    def get(self, request):
        qs = User.objects.filter(is_active=True, profile__isnull=False).select_related(
            "profile", "profile__direction", "profile__service", "profile__superieur_direct"
        ).order_by("profile__direction__nom", "last_name", "username")
        d = request.query_params.get("direction")
        if d:
            qs = qs.filter(profile__direction_id=d)
        s = request.query_params.get("search")
        if s:
            qs = qs.filter(Q(username__icontains=s) | Q(first_name__icontains=s) | Q(last_name__icontains=s))
        data = [{
            "id": u.id, "nom": nom_utilisateur(u), "role": u.profile.role,
            "direction": u.profile.direction.nom if u.profile.direction else None,
            "service": u.profile.service.nom if u.profile.service else None,
            "superieur_direct": u.profile.superieur_direct_id,
            "superieur_nom": nom_utilisateur(u.profile.superieur_direct),
        } for u in qs[:500]]
        return Response(data)

    def patch(self, request):
        if not est_admin_daaf(request.user):
            return Response({"detail": "Réservé à la DAAF."}, status=403)
        try:
            u = User.objects.select_related("profile").get(pk=request.data.get("utilisateur"))
        except (User.DoesNotExist, ValueError, TypeError):
            return Response({"detail": "Utilisateur introuvable."}, status=404)
        sup_id = request.data.get("superieur_direct")
        sup = None
        if sup_id not in (None, ""):
            try:
                sup = User.objects.get(pk=sup_id)
            except (User.DoesNotExist, ValueError):
                return Response({"detail": "Supérieur introuvable."}, status=404)
            if sup.pk == u.pk:
                return Response({"detail": "Un agent ne peut pas être son propre supérieur."}, status=400)
            n, cur = 0, sup  # refus des boucles hiérarchiques
            while cur is not None and n < 50:
                cur = getattr(getattr(cur, "profile", None), "superieur_direct", None)
                if cur is not None and cur.pk == u.pk:
                    return Response({"detail": "Cette affectation créerait une boucle hiérarchique."}, status=400)
                n += 1
        avant = u.profile.superieur_direct_id
        u.profile.superieur_direct = sup
        u.profile.save(update_fields=["superieur_direct"])
        journaliser(request, "UPDATE", None, modele="core.UserProfile", objet_id=u.pk, objet_repr=nom_utilisateur(u),
                    changements={"superieur_direct": {"avant": avant, "apres": sup.pk if sup else None}})
        return Response({"ok": True})
