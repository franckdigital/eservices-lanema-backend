"""API des dossiers clients (/api/labo/dossiers/). Consultation : personnel du laboratoire, de la réception et du secrétariat."""
from django.db.models import Q
from django.shortcuts import get_object_or_404
from rest_framework.response import Response
from rest_framework.views import APIView

from clients.permissions_catalog import user_has_permission
from labo_circuit.views import Lecture
from workflow.audit import journaliser

from . import services
from .models import DossierClient


def _qs(p):
    services.rattraper()
    qs = DossierClient.objects.select_related("client__client_profile")
    if p.get("q"):
        q = p["q"].strip()
        qs = qs.filter(Q(numero__icontains=q) | Q(client__client_profile__raison_sociale__icontains=q) | Q(client__client_profile__code_client__icontains=q)
                       | Q(client__email__icontains=q) | Q(client__last_name__icontains=q) | Q(client__demandes_devis__numero__icontains=q)
                       | Q(client__demandes_analyses__numero__icontains=q) | Q(client__demandes_analyses__fiches_travaux__numero__icontains=q)
                       | Q(client__demandes_analyses__echantillons__code_echantillon__icontains=q)
                       | Q(client__demandes_analyses__fiches_travaux__rapports__reference__icontains=q))
    if p.get("service"):
        qs = qs.filter(client__demandes_analyses__fiches_travaux__suivis_labo__laboratoire_id=p["service"])
    if p.get("du"):
        qs = qs.filter(client__demandes_analyses__fiches_travaux__created_at__date__gte=p["du"])
    if p.get("au"):
        qs = qs.filter(client__demandes_analyses__fiches_travaux__created_at__date__lte=p["au"])
    if p.get("etat") == "en_cours":
        qs = qs.filter(client__demandes_analyses__statut__in=("EN_ATTENTE_ECHANTILLONS", "ECHANTILLONS_RECUS", "EN_COURS", "TERMINEE"))
    elif p.get("etat") == "termines":
        qs = qs.exclude(client__demandes_analyses__statut__in=("EN_ATTENTE_ECHANTILLONS", "ECHANTILLONS_RECUS", "EN_COURS", "TERMINEE"))
    return qs.distinct()


class DossiersView(APIView):
    permission_classes = [Lecture]

    def get(self, request):
        return Response([services.resume(d) for d in _qs(request.query_params)[:300]])


class DossierView(APIView):
    permission_classes = [Lecture]

    def get(self, request, pk):
        d = get_object_or_404(DossierClient, pk=pk)
        tous = services.documents(d, request.user)
        docs = services.filtrer(tous, request.query_params)
        affaires = sorted({x["affaire"] for x in tous if x["affaire"]}, reverse=True)
        return Response({**services.resume(d, tous), "documents": docs, "affaires": affaires,
                         "services": sorted({s.strip() for x in tous for s in x["service"].split(",") if s.strip()}),
                         "types": [{"code": k, "libelle": v, "nombre": len([x for x in tous if x["type"] == k])} for k, v in services.TYPES.items()]})

    def patch(self, request, pk):
        d = get_object_or_404(DossierClient, pk=pk)
        if not (user_has_permission(request.user, "echantillons.manage") or user_has_permission(request.user, "essais.manage")):
            return Response({"detail": "Accès refusé."}, status=403)
        d.notes = request.data.get("notes", d.notes) or ""
        d.save(update_fields=["notes", "updated_at"])
        journaliser(request, "UPDATE", d)
        return Response(services.resume(d))


class DossierClientView(APIView):
    """Dossier d'un client donné (ouvert au besoin), pour les liens depuis les autres écrans."""
    permission_classes = [Lecture]

    def get(self, request, client_id):
        from django.contrib.auth.models import User

        c = get_object_or_404(User, pk=client_id, client_profile__role="CLIENT")
        return Response(services.resume(services.ouvrir(c)))
