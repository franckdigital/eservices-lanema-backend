from datetime import date
from decimal import Decimal

from django.db.models import Q
from django.http import HttpResponse
from django.utils import timezone
from rest_framework import viewsets
from rest_framework.decorators import action
from rest_framework.exceptions import PermissionDenied, ValidationError
from rest_framework.response import Response
from rest_framework.views import APIView

from core.models import Direction
from expenses.models import DossierDepense
from procurement.models import Marche
from referentiels.models import Tiers
from referentiels.permissions import est_encadrement_finance, est_membre_finance
from workflow.audit import AuditMixin, journaliser

from . import exports, services
from .models import ArticleStock, BonEntree, BonSortie, BonTransfert, CategorieStock, DemandeAppro, InventaireMagasin, LigneInventaireMagasin, LotStock, Magasin, MouvementStock, NiveauStock
from .permissions import AccesStock, CatalogueEcriture, Connecte, ReferentielEcriture
from .serializers import (
    ArticleSerializer, BonEntreeSerializer, BonSortieSerializer, BonTransfertSerializer, CategorieSerializer, DemandeSerializer, InventaireSerializer, LigneInventaireSerializer,
    LotSerializer, MagasinSerializer, MouvementSerializer, NiveauSerializer,
)


def _get(model, pk, message):
    o = model.objects.filter(pk=pk).first() if pk else None
    if o is None:
        raise ValidationError({"detail": message})
    return o


def _lignes(data, champs=("quantite",)):
    """Convertit [{article, quantite, ...}] en lignes avec instances d'articles."""
    out = []
    for l in data or []:
        a = _get(ArticleStock, l.get("article"), "Article introuvable.")
        if not a.actif:
            raise ValidationError({"detail": f"L'article {a.designation} est inactif."})
        try:
            q = Decimal(str(l.get("quantite")))
        except Exception:
            raise ValidationError({"detail": "Quantité invalide."})
        if q <= 0:
            raise ValidationError({"detail": "Les quantités doivent être strictement positives."})
        item = {"article": a, "quantite": q}
        for c in ("cout_unitaire", "numero_lot", "date_peremption"):
            if l.get(c) not in (None, ""):
                item[c] = Decimal(str(l[c])) if c == "cout_unitaire" else l[c]
        out.append(item)
    return out


def _date(v):
    return date.fromisoformat(v) if v else None


class AccesView(APIView):
    permission_classes = [Connecte]

    def get(self, request):
        return Response(services.acces(request.user))


class MagasinViewSet(AuditMixin, viewsets.ModelViewSet):
    queryset = Magasin.objects.select_related("responsable", "direction")
    serializer_class = MagasinSerializer
    permission_classes = [ReferentielEcriture]

    def destroy(self, request, *args, **kwargs):
        m = self.get_object()
        if m.mouvements.exists():
            raise ValidationError({"detail": "Ce magasin a un historique : désactivez-le plutôt."})
        return super().destroy(request, *args, **kwargs)


class CategorieViewSet(AuditMixin, viewsets.ModelViewSet):
    queryset = CategorieStock.objects.select_related("compte_stock")
    serializer_class = CategorieSerializer
    permission_classes = [ReferentielEcriture]

    def destroy(self, request, *args, **kwargs):
        if self.get_object().articles.exists():
            raise ValidationError({"detail": "Cette catégorie est utilisée : désactivez-la plutôt."})
        return super().destroy(request, *args, **kwargs)


class ArticleViewSet(AuditMixin, viewsets.ModelViewSet):
    queryset = ArticleStock.objects.select_related("categorie", "fournisseur_habituel")
    serializer_class = ArticleSerializer
    permission_classes = [CatalogueEcriture]
    http_method_names = ["get", "post", "patch", "head", "options"]

    def get_queryset(self):
        qs, p = super().get_queryset(), self.request.query_params
        if p.get("search"):
            qs = qs.filter(Q(designation__icontains=p["search"]) | Q(reference__icontains=p["search"]))
        if p.get("categorie"):
            qs = qs.filter(categorie_id=p["categorie"])
        if p.get("famille"):
            qs = qs.filter(categorie__famille=p["famille"])
        if p.get("actif") in ("0", "1"):
            qs = qs.filter(actif=p["actif"] == "1")
        return qs

    def list(self, request, *args, **kwargs):
        r = super().list(request, *args, **kwargs)
        s = request.query_params.get("statut_stock")
        if s:
            rows = r.data["results"] if isinstance(r.data, dict) and "results" in r.data else r.data
            filtre = [a for a in rows if a["statut_stock"] == s]
            if isinstance(r.data, dict) and "results" in r.data:
                r.data["results"] = filtre
            else:
                r.data = filtre
        return r

    def create(self, request, *args, **kwargs):
        ser = self.get_serializer(data=request.data)
        ser.is_valid(raise_exception=True)
        a = services.creer_article(**ser.validated_data)
        journaliser(request, "CREATE", a)
        return Response(self.get_serializer(a).data, status=201)

    @action(detail=True, methods=["get"])
    def fiche(self, request, pk=None):
        a = self.get_object()
        u = request.user
        if not (est_membre_finance(u) or services.magasins_geres(u)):
            raise PermissionDenied()
        niveaux = NiveauStock.objects.filter(article=a).select_related("magasin")
        lots = LotStock.objects.filter(article=a, quantite__gt=0).select_related("magasin", "article")
        mouv = MouvementStock.objects.filter(article=a).select_related("magasin", "article", "lot", "direction", "par")[:40]
        return Response({"niveaux": NiveauSerializer(niveaux, many=True).data, "lots": LotSerializer(lots, many=True).data, "mouvements": MouvementSerializer(mouv, many=True).data})


class LotViewSet(viewsets.ReadOnlyModelViewSet):
    queryset = LotStock.objects.select_related("magasin", "article")
    serializer_class = LotSerializer
    permission_classes = [AccesStock]

    def get_queryset(self):
        qs, p = super().get_queryset(), self.request.query_params
        if not est_membre_finance(self.request.user):
            qs = qs.filter(magasin_id__in=services.magasins_geres(self.request.user))
        for k, c in (("magasin", "magasin_id"), ("article", "article_id"), ("statut", "statut")):
            if p.get(k):
                qs = qs.filter(**{c: p[k]})
        if p.get("en_stock", "1") == "1":
            qs = qs.filter(quantite__gt=0)
        if p.get("peremption") == "perimes":
            qs = qs.filter(date_peremption__lt=timezone.localdate())
        elif p.get("peremption") == "proches":
            from datetime import timedelta

            qs = qs.filter(date_peremption__gte=timezone.localdate(), date_peremption__lte=timezone.localdate() + timedelta(days=int(p.get("jours", 60))))
        return qs

    @action(detail=True, methods=["post"])
    def quarantaine(self, request, pk=None):
        lot = services.quarantaine(self.get_object(), request.user, bool(request.data.get("mettre", True)), request.data.get("motif", ""))
        journaliser(request, "UPDATE", lot, changements={"statut": lot.statut})
        return Response(self.get_serializer(lot).data)

    @action(detail=False, methods=["post"], url_path="rebuter-perimes")
    def rebuter_perimes(self, request):
        m = _get(Magasin, request.data.get("magasin"), "Magasin introuvable.")
        bon = services.rebuter_perimes(m, request.user)
        journaliser(request, "CREATE", bon, changements={"valeur": str(bon.valeur_totale)})
        return Response(BonSortieSerializer(bon).data, status=201)


class MouvementViewSet(viewsets.ReadOnlyModelViewSet):
    queryset = MouvementStock.objects.select_related("magasin", "article", "lot", "direction", "par")
    serializer_class = MouvementSerializer
    permission_classes = [AccesStock]

    def get_queryset(self):
        qs, p = super().get_queryset(), self.request.query_params
        if not est_membre_finance(self.request.user):
            qs = qs.filter(magasin_id__in=services.magasins_geres(self.request.user))
        for k, c in (("magasin", "magasin_id"), ("article", "article_id"), ("type", "type_mouvement"), ("direction", "direction_id")):
            if p.get(k):
                qs = qs.filter(**{c: p[k]})
        if p.get("du"):
            qs = qs.filter(date_mouvement__gte=p["du"])
        if p.get("au"):
            qs = qs.filter(date_mouvement__lte=p["au"])
        return qs


class _DocumentViewSet(viewsets.ReadOnlyModelViewSet):
    permission_classes = [AccesStock]
    champ_magasin = "magasin_id"

    def get_queryset(self):
        qs, p = super().get_queryset(), self.request.query_params
        if not est_membre_finance(self.request.user):
            qs = qs.filter(**{f"{self.champ_magasin}__in": services.magasins_geres(self.request.user)})
        if p.get("statut"):
            qs = qs.filter(statut=p["statut"])
        if p.get("magasin"):
            qs = qs.filter(**{self.champ_magasin: p["magasin"]})
        return qs

    def _reponse(self, obj, status=200):
        return Response(self.get_serializer(self.queryset.model.objects.get(pk=obj.pk)).data, status=status)


class BonEntreeViewSet(_DocumentViewSet):
    queryset = BonEntree.objects.select_related("magasin", "fournisseur", "dossier_depense", "marche", "cree_par", "valide_par").prefetch_related("lignes__article")
    serializer_class = BonEntreeSerializer

    def create(self, request, *args, **kwargs):
        raise ValidationError({"detail": "Utilisez l'action « creer »."})

    @action(detail=False, methods=["post"])
    def creer(self, request):
        d = request.data
        m = _get(Magasin, d.get("magasin"), "Magasin introuvable.")
        f = Tiers.objects.filter(pk=d["fournisseur"]).first() if d.get("fournisseur") else None
        dep = DossierDepense.objects.filter(pk=d["dossier_depense"]).first() if d.get("dossier_depense") else None
        mar = Marche.objects.filter(pk=d["marche"]).first() if d.get("marche") else None
        bon = services.creer_bon_entree(request.user, m, _lignes(d.get("lignes")), _date(d.get("date_entree")), d.get("origine", "ACHAT"), f, d.get("reference_bl", ""), dep, mar, d.get("observation", ""))
        journaliser(request, "CREATE", bon)
        return self._reponse(bon, 201)

    @action(detail=True, methods=["post"])
    def valider(self, request, pk=None):
        bon = services.valider_bon_entree(self.get_object(), request.user)
        journaliser(request, "UPDATE", bon, changements={"statut": "VALIDE"})
        return self._reponse(bon)

    @action(detail=True, methods=["post"])
    def annuler(self, request, pk=None):
        return self._reponse(services.annuler_bon(self.get_object(), request.user))


class BonSortieViewSet(_DocumentViewSet):
    queryset = BonSortie.objects.select_related("magasin", "direction", "demande", "cree_par").prefetch_related("lignes__article")
    serializer_class = BonSortieSerializer

    def get_queryset(self):
        qs = super().get_queryset()
        if self.request.query_params.get("direction"):
            qs = qs.filter(direction_id=self.request.query_params["direction"])
        return qs

    def create(self, request, *args, **kwargs):
        raise ValidationError({"detail": "Utilisez l'action « creer »."})

    @action(detail=False, methods=["post"])
    def creer(self, request):
        d = request.data
        m = _get(Magasin, d.get("magasin"), "Magasin introuvable.")
        direction = Direction.objects.filter(pk=d["direction"]).first() if d.get("direction") else None
        bon = services.creer_bon_sortie(request.user, m, _lignes(d.get("lignes")), _date(d.get("date_sortie")), d.get("motif", "CONSOMMATION"), direction, None, d.get("beneficiaire", ""), None, d.get("observation", ""))
        journaliser(request, "CREATE", bon)
        return self._reponse(bon, 201)

    @action(detail=True, methods=["post"])
    def valider(self, request, pk=None):
        bon = services.valider_bon_sortie(self.get_object(), request.user)
        journaliser(request, "UPDATE", bon, changements={"statut": "VALIDE", "valeur": str(bon.valeur_totale)})
        return self._reponse(bon)

    @action(detail=True, methods=["post"])
    def annuler(self, request, pk=None):
        return self._reponse(services.annuler_bon(self.get_object(), request.user))


class BonTransfertViewSet(_DocumentViewSet):
    queryset = BonTransfert.objects.select_related("magasin_source", "magasin_destination", "cree_par").prefetch_related("lignes__article")
    serializer_class = BonTransfertSerializer
    champ_magasin = "magasin_source_id"

    def get_queryset(self):
        qs = viewsets.ReadOnlyModelViewSet.get_queryset(self)
        u, p = self.request.user, self.request.query_params
        if not est_membre_finance(u):
            ids = services.magasins_geres(u)
            qs = qs.filter(Q(magasin_source_id__in=ids) | Q(magasin_destination_id__in=ids))
        if p.get("statut"):
            qs = qs.filter(statut=p["statut"])
        return qs

    def create(self, request, *args, **kwargs):
        raise ValidationError({"detail": "Utilisez l'action « creer »."})

    @action(detail=False, methods=["post"])
    def creer(self, request):
        d = request.data
        s, dest = _get(Magasin, d.get("magasin_source"), "Magasin source introuvable."), _get(Magasin, d.get("magasin_destination"), "Magasin destination introuvable.")
        t = services.creer_transfert(request.user, s, dest, _lignes(d.get("lignes")), _date(d.get("date_transfert")), d.get("observation", ""))
        journaliser(request, "CREATE", t)
        return self._reponse(t, 201)

    @action(detail=True, methods=["post"])
    def expedier(self, request, pk=None):
        t = services.expedier_transfert(self.get_object(), request.user)
        journaliser(request, "UPDATE", t, changements={"statut": "EXPEDIE"})
        return self._reponse(t)

    @action(detail=True, methods=["post"])
    def recevoir(self, request, pk=None):
        t = services.recevoir_transfert(self.get_object(), request.user)
        journaliser(request, "UPDATE", t, changements={"statut": "RECU"})
        return self._reponse(t)

    @action(detail=True, methods=["post"])
    def annuler(self, request, pk=None):
        return self._reponse(services.annuler_bon(self.get_object(), request.user))


class DemandeViewSet(viewsets.ReadOnlyModelViewSet):
    queryset = DemandeAppro.objects.select_related("magasin", "direction", "demandeur", "decide_par", "dossier_depense").prefetch_related("lignes__article")
    serializer_class = DemandeSerializer
    permission_classes = [Connecte]

    def get_queryset(self):
        qs, u, p = super().get_queryset(), self.request.user, self.request.query_params
        if not est_membre_finance(u):
            qs = qs.filter(Q(demandeur=u) | Q(magasin_id__in=services.magasins_geres(u)))
        if p.get("mine") == "1":
            qs = qs.filter(demandeur=u)
        if p.get("statut"):
            qs = qs.filter(statut=p["statut"])
        if p.get("a_traiter") == "1":
            ids = services.magasins_geres(u)
            qs = qs.filter(magasin_id__in=ids, statut__in=("SOUMISE", "VALIDEE")).exclude(demandeur=u, statut="SOUMISE")
        return qs

    @action(detail=False, methods=["post"])
    def creer(self, request):
        d = request.data
        m = _get(Magasin, d.get("magasin"), "Magasin introuvable.")
        direction = Direction.objects.filter(pk=d["direction"]).first() if d.get("direction") else None
        dem = services.creer_demande(request.user, m, _lignes(d.get("lignes")), d.get("objet", ""), d.get("type_demande", "INTERNE"), direction, None, bool(d.get("urgence")), _date(d.get("date_souhaitee")))
        if d.get("soumettre"):
            services.soumettre_demande(dem, request.user)
        journaliser(request, "CREATE", dem)
        return Response(self.get_serializer(DemandeAppro.objects.get(pk=dem.pk)).data, status=201)

    @action(detail=True, methods=["post"])
    def agir(self, request, pk=None):
        dem, u, d = self.get_object(), request.user, request.data
        a = d.get("action")
        if a not in self.get_serializer(dem).get_actions(dem):
            raise ValidationError({"detail": f"Action « {a} » impossible pour vous à ce stade."})
        if a == "soumettre":
            services.soumettre_demande(dem, u)
        elif a == "annuler":
            dem.statut = "ANNULEE"
            dem.save(update_fields=["statut"])
        elif a == "valider":
            services.decider_demande(dem, u, "VALIDEE", d.get("accordees"), d.get("motif", ""))
        elif a == "rejeter":
            services.decider_demande(dem, u, "REJETEE", None, d.get("motif", ""))
        elif a == "servir":
            services.servir_demande(dem, u)
        elif a == "transformer":
            services.transformer_en_depense(dem, u)
        journaliser(request, "UPDATE", dem, changements={"action": a})
        return Response(self.get_serializer(DemandeAppro.objects.get(pk=dem.pk)).data)


class InventaireViewSet(viewsets.ReadOnlyModelViewSet):
    queryset = InventaireMagasin.objects.select_related("magasin")
    serializer_class = InventaireSerializer
    permission_classes = [AccesStock]

    def get_queryset(self):
        qs = super().get_queryset()
        if not est_membre_finance(self.request.user):
            qs = qs.filter(magasin_id__in=services.magasins_geres(self.request.user))
        return qs

    @action(detail=False, methods=["post"])
    def ouvrir(self, request):
        m = _get(Magasin, request.data.get("magasin"), "Magasin introuvable.")
        inv = services.ouvrir_inventaire(request.user, m, request.data.get("libelle", ""), _date(request.data.get("date_inventaire")))
        journaliser(request, "CREATE", inv, changements={"lignes": inv.lignes.count()})
        return Response(self.get_serializer(inv).data, status=201)

    @action(detail=True, methods=["get"])
    def lignes(self, request, pk=None):
        qs = self.get_object().lignes.select_related("article", "lot")
        if request.query_params.get("ecarts") == "1":
            qs = [l for l in qs if l.ecart]
        return Response(LigneInventaireSerializer(qs, many=True).data)

    @action(detail=True, methods=["post"])
    def compter(self, request, pk=None):
        inv = self.get_object()
        ligne = _get(LigneInventaireMagasin, request.data.get("ligne"), "Ligne introuvable.")
        if ligne.inventaire_id != inv.pk:
            raise ValidationError({"detail": "Ligne d'un autre inventaire."})
        return Response(LigneInventaireSerializer(services.compter(ligne, request.user, request.data.get("quantite"), request.data.get("commentaire", ""))).data)

    @action(detail=True, methods=["post"])
    def cloturer(self, request, pk=None):
        inv = services.cloturer_inventaire_stock(self.get_object(), request.user, bool(request.data.get("forcer")))
        journaliser(request, "UPDATE", inv, changements={"statut": "CLOS"})
        return Response(self.get_serializer(inv).data)

    @action(detail=True, methods=["post"])
    def ajuster(self, request, pk=None):
        inv, n = services.ajuster_inventaire(self.get_object(), request.user)
        journaliser(request, "UPDATE", inv, changements={"statut": "AJUSTE", "ajustements": n})
        return Response({**self.get_serializer(inv).data, "ajustements": n})


class DashboardView(APIView):
    permission_classes = [AccesStock]

    def get(self, request):
        return Response(services.dashboard(request.user))


class AlertesView(APIView):
    permission_classes = [AccesStock]

    def get(self, request):
        ids = None if est_membre_finance(request.user) else services.magasins_geres(request.user)
        return Response(services.alertes(ids))


class EtatsView(APIView):
    """États de stock valorisés, consommations par service, valorisation par compte. `?fmt=xlsx` pour l'export."""

    permission_classes = [Connecte]

    def get(self, request, etat):
        u, p = request.user, request.query_params
        if etat == "consommations":
            direction = p.get("direction")
            if not (est_membre_finance(u) or services.magasins_geres(u)):
                a = services.acces(u)
                if not a["responsable"]:
                    raise PermissionDenied()
                direction = a["direction"]  # un responsable ne voit que la consommation de sa direction
            d = services.consommations(_date(p.get("du")), _date(p.get("au")), direction)
            if p.get("fmt") == "xlsx":
                return exports.reponse_xlsx(exports.consommations_xlsx(d), "consommations-par-service.xlsx")
            return Response(d)
        if not (est_membre_finance(u) or services.magasins_geres(u)):
            raise PermissionDenied()
        au = _date(p.get("au"))
        if etat == "stock":
            rows = services.etat_stock(au, Magasin.objects.filter(pk=p["magasin"]).first() if p.get("magasin") else None, CategorieStock.objects.filter(pk=p["categorie"]).first() if p.get("categorie") else None)
            if p.get("fmt") == "xlsx":
                return exports.reponse_xlsx(exports.stock_xlsx(rows, au), "etat-de-stock.xlsx")
            return Response({"au": au or timezone.localdate(), "total": sum((r["valeur"] for r in rows), Decimal("0")), "lignes": rows})
        if etat == "valorisation":
            return Response({"au": au or timezone.localdate(), "lignes": services.valorisation_comptable(au)})
        raise ValidationError({"detail": "État inconnu."})


class ImportView(APIView):
    permission_classes = [ReferentielEcriture]

    def post(self, request):
        r = services.importer_stock_existant(request.user)
        journaliser(request, "CREATE", modele="inventory.import", objet_id="0", objet_repr="Reprise du stock existant", changements=r)
        return Response(r)
