from datetime import date, timedelta
from decimal import Decimal

from django.db.models import Q, Sum
from django.db.models.functions import TruncMonth
from django.http import HttpResponse
from django.utils import timezone
from rest_framework import permissions, status, viewsets
from rest_framework.decorators import action
from rest_framework.exceptions import PermissionDenied, ValidationError
from rest_framework.parsers import FormParser, JSONParser, MultiPartParser
from rest_framework.response import Response
from rest_framework.views import APIView

from comptabilite_caisse.models import Caisse, MouvementCaisse
from comptabilite_tresorerie.models import CompteBancaire, MouvementBancaire
from referentiels.permissions import est_membre_finance
from workflow.audit import AuditMixin, journaliser

from . import exports, services
from .models import ArreteCaisse, LigneReleve, PrevisionManuelle, ReleveBancaire, VirementInterne
from .permissions import LectureTresorerie, PrevisionPermission, est_comptable, peut_prevoir
from .serializers import (
    ArreteSerializer, CaisseSerializer, CompteSerializer, LigneReleveSerializer, MouvementCandidatSerializer, MouvementCaisseSerializer, MouvementSerializer,
    PrevisionSerializer, RapprochementSerializer, ReleveSerializer, VirementInterneSerializer,
)


def _jour(v):
    if not v:
        return None
    try:
        return date.fromisoformat(str(v)[:10])
    except ValueError:
        raise ValidationError({"date": "Date invalide (format AAAA-MM-JJ)."})


class CompteViewSet(AuditMixin, viewsets.ModelViewSet):
    queryset = CompteBancaire.objects.select_related("compte_comptable")
    serializer_class = CompteSerializer
    permission_classes = [LectureTresorerie]

    def destroy(self, request, *args, **kwargs):
        c = self.get_object()
        if c.mouvements.exists() or c.releves.exists():
            return Response({"detail": "Ce compte a des mouvements ou des relevés : désactivez-le plutôt que de le supprimer."}, status=400)
        return super().destroy(request, *args, **kwargs)


class CaisseViewSet(AuditMixin, viewsets.ModelViewSet):
    queryset = Caisse.objects.select_related("responsable", "compte_comptable")
    serializer_class = CaisseSerializer
    permission_classes = [LectureTresorerie]

    def destroy(self, request, *args, **kwargs):
        if self.get_object().mouvements.exists():
            return Response({"detail": "Cette caisse a des mouvements : désactivez-la plutôt que de la supprimer."}, status=400)
        return super().destroy(request, *args, **kwargs)


class MouvementViewSet(viewsets.ModelViewSet):
    """Historique et saisie des mouvements bancaires."""

    queryset = MouvementBancaire.objects.select_related("compte", "saisi_par")
    serializer_class = MouvementSerializer
    permission_classes = [LectureTresorerie]
    http_method_names = ["get", "post", "delete", "head", "options"]

    def get_queryset(self):
        qs, p = super().get_queryset(), self.request.query_params
        for param, champ in (("compte", "compte_id"), ("sens", "type_mouvement"), ("source", "source")):
            if p.get(param):
                qs = qs.filter(**{champ: p[param]})
        if p.get("rapproche") in ("true", "false"):
            qs = qs.filter(rapproche=p["rapproche"] == "true")
        if p.get("du"):
            qs = qs.filter(date_mouvement__gte=p["du"])
        if p.get("au"):
            qs = qs.filter(date_mouvement__lte=p["au"])
        if p.get("search"):
            qs = qs.filter(Q(libelle__icontains=p["search"]) | Q(reference__icontains=p["search"]))
        return qs

    def list(self, request, *args, **kwargs):
        return Response(self.get_serializer(self.filter_queryset(self.get_queryset())[:500], many=True).data)

    def create(self, request, *args, **kwargs):
        ser = self.get_serializer(data=request.data)
        ser.is_valid(raise_exception=True)
        d = ser.validated_data
        m = services.mouvement_bancaire(request.user, d["compte"], d["type_mouvement"], d["montant"], d.get("date_mouvement"), d.get("libelle", ""), d.get("reference", ""))
        journaliser(request, "CREATE", m, changements={"montant": str(m.montant), "sens": m.type_mouvement})
        return Response(self.get_serializer(m).data, status=status.HTTP_201_CREATED)

    def destroy(self, request, *args, **kwargs):
        m = self.get_object()
        if m.rapproche or m.source != "MANUEL" or hasattr(m, "liaison") or m.lignes_releve.exists():
            raise ValidationError({"detail": "Seul un mouvement saisi manuellement, non rapproché et non rattaché peut être supprimé."})
        journaliser(request, "DELETE", None, modele="comptabilite_tresorerie.MouvementBancaire", objet_id=m.pk, objet_repr=str(m), changements={"montant": str(m.montant)})
        m.delete()
        return Response(status=204)

    @action(detail=False, methods=["get"])
    def export(self, request):
        if not est_membre_finance(request.user):
            raise PermissionDenied("Réservé au pôle financier.")
        rep = HttpResponse(exports.mouvements_xlsx(self.filter_queryset(self.get_queryset())), content_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")
        rep["Content-Disposition"] = 'attachment; filename="mouvements_bancaires.xlsx"'
        return rep


class MouvementCaisseViewSet(viewsets.ModelViewSet):
    queryset = MouvementCaisse.objects.select_related("caisse", "saisi_par")
    serializer_class = MouvementCaisseSerializer
    permission_classes = [LectureTresorerie]
    http_method_names = ["get", "post", "head", "options"]

    def get_permissions(self):
        return [permissions.IsAuthenticated()] if self.request.method == "POST" else super().get_permissions()

    def get_queryset(self):
        qs = super().get_queryset()
        if self.request.query_params.get("caisse"):
            qs = qs.filter(caisse_id=self.request.query_params["caisse"])
        return qs

    def list(self, request, *args, **kwargs):
        return Response(self.get_serializer(self.filter_queryset(self.get_queryset())[:500], many=True).data)

    def create(self, request, *args, **kwargs):
        ser = self.get_serializer(data=request.data)
        ser.is_valid(raise_exception=True)
        d = ser.validated_data
        caisse = d["caisse"]
        # l'Agent comptable ou le responsable désigné de la caisse
        if not (est_comptable(request.user) or caisse.responsable_id == request.user.pk):
            raise PermissionDenied("Seuls l'Agent comptable et le responsable de la caisse peuvent y enregistrer des mouvements.")
        m = services.mouvement_caisse(request.user, caisse, d["type_mouvement"], d["montant"], d.get("motif", ""), d.get("reference", ""))
        journaliser(request, "CREATE", m, changements={"montant": str(m.montant), "sens": m.type_mouvement, "caisse": caisse.nom})
        return Response(self.get_serializer(m).data, status=status.HTTP_201_CREATED)


class ArreteViewSet(viewsets.ModelViewSet):
    queryset = ArreteCaisse.objects.select_related("caisse", "arrete_par")
    serializer_class = ArreteSerializer
    permission_classes = [LectureTresorerie]
    http_method_names = ["get", "post", "head", "options"]

    def create(self, request, *args, **kwargs):
        ser = self.get_serializer(data=request.data)
        ser.is_valid(raise_exception=True)
        d = ser.validated_data
        a = services.arreter_caisse(request.user, d["caisse"], d["solde_compte"], d.get("observation", ""), d.get("date_arrete"))
        journaliser(request, "CREATE", a, changements={"ecart": str(a.ecart)})
        return Response(self.get_serializer(a).data, status=status.HTTP_201_CREATED)


class VirementInterneViewSet(viewsets.ModelViewSet):
    queryset = VirementInterne.objects.select_related("compte_source", "caisse_source", "compte_cible", "caisse_cible", "cree_par")
    serializer_class = VirementInterneSerializer
    permission_classes = [LectureTresorerie]
    http_method_names = ["get", "post", "head", "options"]

    def create(self, request, *args, **kwargs):
        ser = self.get_serializer(data=request.data)
        ser.is_valid(raise_exception=True)
        d = ser.validated_data
        v = services.virement_interne(request.user, d["montant"], d.get("date_virement"), d.get("motif", ""), d.get("compte_source"), d.get("caisse_source"), d.get("compte_cible"), d.get("caisse_cible"))
        journaliser(request, "CREATE", v, changements={"montant": str(v.montant)})
        return Response(self.get_serializer(v).data, status=status.HTTP_201_CREATED)


class FluxView(APIView):
    """Encaissements et paiements des lots 3 et 4 à rattacher à un compte ou une caisse."""

    permission_classes = [LectureTresorerie]

    def get(self, request):
        return Response(services.flux_a_rattacher())

    def post(self, request):
        p = request.data
        compte = CompteBancaire.objects.filter(pk=p.get("compte")).first() if p.get("compte") else None
        caisse = Caisse.objects.filter(pk=p.get("caisse")).first() if p.get("caisse") else None
        liaison = services.rattacher_flux(request.user, p.get("flux_type"), p.get("flux_id"), compte, caisse)
        journaliser(request, "OTHER", modele="treasury.LiaisonFlux", objet_id=liaison.pk, objet_repr=f"{liaison.flux_type} #{liaison.flux_id}", changements={"compte": compte.pk if compte else None, "caisse": caisse.pk if caisse else None})
        return Response({"ok": True}, status=status.HTTP_201_CREATED)


class ReleveViewSet(viewsets.ReadOnlyModelViewSet):
    queryset = ReleveBancaire.objects.select_related("compte", "importe_par")
    serializer_class = ReleveSerializer
    permission_classes = [LectureTresorerie]
    parser_classes = [JSONParser, FormParser, MultiPartParser]

    def get_queryset(self):
        qs = super().get_queryset()
        if self.request.query_params.get("compte"):
            qs = qs.filter(compte_id=self.request.query_params["compte"])
        return qs

    def retrieve(self, request, *args, **kwargs):
        r = self.get_object()
        rap = services.ouvrir_rapprochement(r) if est_comptable(request.user) else getattr(r, "rapprochement", None)
        data = ReleveSerializer(r).data
        data["lignes"] = LigneReleveSerializer(r.lignes.select_related("mouvement"), many=True).data
        if rap:
            s = services.situation_rapprochement(rap)
            data["rapprochement"] = {**RapprochementSerializer(rap).data, **{k: v for k, v in s.items() if k != "suspens"},
                                     "suspens": MouvementCandidatSerializer(s["suspens"], many=True).data}
        return Response(data)

    @action(detail=False, methods=["post"])
    def importer(self, request):
        if not est_comptable(request.user):
            raise PermissionDenied("L'import des relevés relève de l'Agent comptable.")
        compte = CompteBancaire.objects.filter(pk=request.data.get("compte")).first()
        f = request.FILES.get("fichier")
        if compte is None or f is None:
            raise ValidationError({"detail": "Compte et fichier sont obligatoires."})
        if f.size > 10 * 1024 * 1024:
            raise ValidationError({"fichier": "Fichier trop volumineux (10 Mo maximum)."})
        releve, bilan = services.importer_releve(request.user, compte, f, request.data.get("solde_initial"), request.data.get("solde_final"))
        rap = services.ouvrir_rapprochement(releve)
        bilan["rapprochees_automatiquement"] = services.rapprocher_auto(releve)
        journaliser(request, "OTHER", releve, modele="treasury.ReleveBancaire", changements=bilan)
        return Response({"id": releve.pk, **bilan, "rapprochement": rap.pk}, status=status.HTTP_201_CREATED)

    @action(detail=True, methods=["post"], url_path="rapprocher-auto")
    def rapprocher_auto(self, request, pk=None):
        if not est_comptable(request.user):
            raise PermissionDenied("Réservé à l'Agent comptable.")
        r = self.get_object()
        if services.ouvrir_rapprochement(r).statut != "EN_COURS":
            raise ValidationError({"detail": "Ce rapprochement est validé."})
        return Response({"rapprochees": services.rapprocher_auto(r)})

    @action(detail=True, methods=["patch"], url_path="soldes")
    def soldes(self, request, pk=None):
        if not est_comptable(request.user):
            raise PermissionDenied("Réservé à l'Agent comptable.")
        r = self.get_object()
        if services.ouvrir_rapprochement(r).statut != "EN_COURS":
            raise ValidationError({"detail": "Ce rapprochement est validé."})
        for champ in ("solde_initial", "solde_final"):
            if champ in request.data:
                setattr(r, champ, services._dec(request.data[champ], champ) if request.data[champ] not in (None, "") else None)
        r.save(update_fields=["solde_initial", "solde_final"])
        return Response(ReleveSerializer(r).data)

    @action(detail=True, methods=["post"])
    def valider(self, request, pk=None):
        if not est_comptable(request.user):
            raise PermissionDenied("La validation du rapprochement relève de l'Agent comptable.")
        r = services.ouvrir_rapprochement(self.get_object())
        r = services.valider_rapprochement(request.user, r, request.data.get("commentaire", ""), bool(request.data.get("avec_ecart")))
        journaliser(request, "VALIDATE", r, modele="treasury.Rapprochement", changements={"statut": r.statut, "ecart_residuel": str(r.ecart_residuel)})
        return Response(RapprochementSerializer(r).data)


class LigneReleveViewSet(viewsets.GenericViewSet):
    queryset = LigneReleve.objects.select_related("releve", "releve__compte", "mouvement")
    permission_classes = [LectureTresorerie]

    @action(detail=True, methods=["get"])
    def candidats(self, request, pk=None):
        l = self.get_object()
        qs = MouvementBancaire.objects.filter(compte=l.releve.compte, type_mouvement=l.sens, montant=l.montant, rapproche=False).exclude(lignes_releve__statut="RAPPROCHEE").order_by("-date_mouvement")[:20]
        return Response(MouvementCandidatSerializer(qs, many=True).data)

    @action(detail=True, methods=["post"])
    def agir(self, request, pk=None):
        l, p = self.get_object(), request.data
        code = p.get("action")
        if code == "lier":
            m = MouvementBancaire.objects.filter(pk=p.get("mouvement")).first()
            if m is None:
                raise ValidationError({"mouvement": "Mouvement introuvable."})
            services.lier_ligne(l, m)
        elif code == "delier":
            services.delier_ligne(l)
        elif code == "creer_mouvement":
            services.creer_mouvement_depuis_ligne(request.user, l, p.get("libelle", ""))
        elif code == "ecart":
            services.justifier_ecart(l, p.get("commentaire", ""))
        else:
            raise ValidationError({"action": "Action inconnue."})
        journaliser(request, "OTHER", l, modele="treasury.LigneReleve", changements={"action": code})
        l.refresh_from_db()
        return Response(LigneReleveSerializer(l).data)


class PrevisionViewSet(AuditMixin, viewsets.ModelViewSet):
    queryset = PrevisionManuelle.objects.select_related("cree_par")
    serializer_class = PrevisionSerializer
    permission_classes = [PrevisionPermission]

    def perform_create(self, serializer):
        serializer.save(cree_par=self.request.user)
        journaliser(self.request, "CREATE", serializer.instance, changements={"montant": str(serializer.instance.montant)})


class ProjectionView(APIView):
    permission_classes = [PrevisionPermission]

    def get(self, request):
        horizon = int(request.query_params.get("horizon") or 90)
        pas = 30 if request.query_params.get("pas") == "mois" else 7
        if not 7 <= horizon <= 365:
            raise ValidationError({"horizon": "L'horizon doit être compris entre 7 et 365 jours."})
        return Response(services.projection(horizon, pas))


class AlertesView(APIView):
    permission_classes = [LectureTresorerie]

    def get(self, request):
        return Response(services.alertes())


class EtatView(APIView):
    permission_classes = [LectureTresorerie]

    def get(self, request):
        fin = _jour(request.query_params.get("au")) or timezone.localdate()
        debut = _jour(request.query_params.get("du")) or fin.replace(day=1)
        if debut > fin:
            raise ValidationError({"du": "La date de début suit la date de fin."})
        etat = services.etat_tresorerie(debut, fin)
        fmt = request.query_params.get("fmt")
        if fmt in ("xlsx", "pdf"):
            contenu, mime = (exports.etat_xlsx(etat), "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet") if fmt == "xlsx" else (exports.etat_pdf(etat), "application/pdf")
            journaliser(request, "OTHER", modele="treasury.Etat", objet_repr=f"Export {fmt} de l'état de trésorerie {debut} - {fin}")
            rep = HttpResponse(contenu, content_type=mime)
            rep["Content-Disposition"] = f'attachment; filename="etat_tresorerie.{fmt}"'
            return rep
        return Response(etat)


class DashboardView(APIView):
    permission_classes = [LectureTresorerie]

    def get(self, request):
        pos = services.position()
        aujourdhui = timezone.localdate()
        debut = (aujourdhui.replace(day=1) - timedelta(days=150)).replace(day=1)
        flux = {}
        for m in MouvementBancaire.objects.filter(date_mouvement__gte=debut).annotate(mois=TruncMonth("date_mouvement")).values("mois", "type_mouvement").annotate(t=Sum("montant")):
            flux.setdefault(m["mois"].strftime("%Y-%m"), {"encaissements": Decimal("0"), "decaissements": Decimal("0")})["encaissements" if m["type_mouvement"] == "CREDIT" else "decaissements"] = m["t"]
        proj = services.projection(90, 7) if peut_prevoir(request.user) else None
        return Response({
            "position": pos, "flux_mensuels": [{"mois": k, **v} for k, v in sorted(flux.items())],
            "projection": proj and {k: v for k, v in proj.items() if k != "echeancier"}, "alertes": services.alertes(),
            "flux_a_rattacher": len(services.flux_a_rattacher()), "non_rapproches": MouvementBancaire.objects.filter(rapproche=False).count(),
        })
