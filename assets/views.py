import io

from django.db.models import Q
from django.http import HttpResponse
from django.utils import timezone
from rest_framework import status, viewsets
from rest_framework.decorators import action
from rest_framework.exceptions import PermissionDenied, ValidationError
from rest_framework.response import Response
from rest_framework.views import APIView

from budget.permissions import est_responsable
from expenses.models import DossierDepense
from referentiels.models import ExerciceBudgetaire, Tiers
from referentiels.permissions import est_encadrement_finance, est_membre_finance
from treasury.permissions import est_comptable
from workflow.audit import AuditMixin, journaliser

from . import exports, services
from .models import CategorieImmobilisation, Immobilisation, Inventaire, LigneAmortissement, LigneInventaire, Localisation, Maintenance, PieceImmobilisation, SortiePatrimoine
from .permissions import ComptabilisationPermission, InventairePermission, PatrimoineLecture, RegistreLecture
from .serializers import (
    CategorieSerializer, DepreciationSerializer, ImmobilisationDetailSerializer, ImmobilisationSerializer, InventaireSerializer, LigneAmortissementSerializer,
    LigneInventaireSerializer, LocalisationSerializer, MaintenanceSerializer, MouvementSerializer, PieceSerializer, SortieSerializer,
)


def exercice_demande(request):
    eid = request.query_params.get("exercice")
    qs = ExerciceBudgetaire.objects.all()
    return qs.filter(pk=eid).first() if eid else (qs.filter(est_courant=True).first() or qs.first())


def _get(model, pk, message):
    o = model.objects.filter(pk=pk).first() if pk else None
    if o is None:
        raise ValidationError({"detail": message})
    return o


class CategorieViewSet(AuditMixin, viewsets.ModelViewSet):
    queryset = CategorieImmobilisation.objects.select_related("compte_immobilisation", "compte_amortissement", "compte_dotation")
    serializer_class = CategorieSerializer
    permission_classes = [PatrimoineLecture]

    def destroy(self, request, *args, **kwargs):
        c = self.get_object()
        if c.immobilisations.exists():
            raise ValidationError({"detail": "Cette catégorie est utilisée : désactivez-la plutôt."})
        return super().destroy(request, *args, **kwargs)


class LocalisationViewSet(AuditMixin, viewsets.ModelViewSet):
    queryset = Localisation.objects.select_related("parent")
    serializer_class = LocalisationSerializer
    permission_classes = [PatrimoineLecture]

    def destroy(self, request, *args, **kwargs):
        l = self.get_object()
        if l.enfants.exists() or l.immobilisations.exists():
            raise ValidationError({"detail": "Cette localisation contient des sous-localisations ou des biens : désactivez-la plutôt."})
        return super().destroy(request, *args, **kwargs)


class ImmobilisationViewSet(AuditMixin, viewsets.ModelViewSet):
    queryset = Immobilisation.objects.select_related("categorie", "direction", "localisation", "responsable", "fournisseur", "marche", "dossier_depense")
    serializer_class = ImmobilisationSerializer
    permission_classes = [RegistreLecture]
    http_method_names = ["get", "post", "patch", "head", "options"]

    def get_serializer_class(self):
        return ImmobilisationDetailSerializer if self.action == "retrieve" else ImmobilisationSerializer

    def get_queryset(self):
        qs, u, p = super().get_queryset(), self.request.user, self.request.query_params
        if not est_membre_finance(u):
            qs = qs.filter(direction_id=u.profile.direction_id)
        for k, c in (("categorie", "categorie_id"), ("statut", "statut"), ("direction", "direction_id"), ("localisation", "localisation_id"), ("responsable", "responsable_id")):
            if p.get(k):
                qs = qs.filter(**{c: p[k]})
        if p.get("search"):
            s = p["search"]
            qs = qs.filter(Q(designation__icontains=s) | Q(numero__icontains=s) | Q(numero_serie__icontains=s) | Q(marque__icontains=s))
        return qs

    def create(self, request, *args, **kwargs):
        ser = ImmobilisationSerializer(data=request.data, context={"request": request})
        ser.is_valid(raise_exception=True)
        imm = services.creer_immobilisation(request.user, **ser.validated_data)
        journaliser(request, "CREATE", imm, changements={"valeur": str(imm.valeur_acquisition)})
        return Response(ImmobilisationDetailSerializer(imm, context={"request": request}).data, status=201)

    def partial_update(self, request, *args, **kwargs):
        imm = self.get_object()
        if not imm.actif:
            raise ValidationError({"detail": "Un bien sorti du patrimoine n'est plus modifiable."})
        ser = ImmobilisationSerializer(imm, data=request.data, partial=True, context={"request": request})
        ser.is_valid(raise_exception=True)
        interdit = {"valeur_acquisition", "date_acquisition", "date_mise_en_service", "valeur_residuelle", "duree_ans", "categorie"}
        if imm.amortissements.filter(statut="COMPTABILISE").exists() and interdit & set(ser.validated_data):
            raise ValidationError({"detail": "Des amortissements sont comptabilisés : valeur, dates, durée et catégorie ne sont plus modifiables."})
        ser.save()
        journaliser(request, "UPDATE", imm, changements={k: str(v) for k, v in ser.validated_data.items()})
        return Response(ImmobilisationDetailSerializer(imm, context={"request": request}).data)

    @action(detail=False, methods=["post"], url_path="depuis-depense")
    def depuis_depense(self, request):
        if not est_encadrement_finance(request.user):
            raise PermissionDenied("Réservé au pôle financier.")
        d = _get(DossierDepense, request.data.get("dossier"), "Dossier de dépense introuvable.")
        champs = {k: v for k, v in request.data.items() if k in ("categorie", "designation", "valeur_acquisition", "duree_ans", "numero_serie", "marque", "modele", "date_mise_en_service", "garantie_fin")}
        champs["categorie"] = _get(CategorieImmobilisation, champs.get("categorie"), "Choisissez une catégorie.")
        imm = services.immobiliser_depense(d, request.user, **champs)
        journaliser(request, "CREATE", imm, changements={"depense": d.numero})
        return Response(ImmobilisationDetailSerializer(imm, context={"request": request}).data, status=201)

    @action(detail=False, methods=["get"], url_path="depenses-a-immobiliser")
    def depenses_a_immobiliser(self, request):
        """Dossiers de dépense d'investissement liquidés ou payés dont la valeur n'est pas entièrement immobilisée."""
        if not est_membre_finance(request.user):
            raise PermissionDenied()
        out = []
        for d in DossierDepense.objects.filter(statut__in=("LIQUIDE", "EN_ORDONNANCEMENT", "ORDONNANCE", "TRANSMIS_AC", "PRIS_EN_CHARGE", "PAYE"), ligne__nature="INVESTISSEMENT"):
            valeur = d.montant_liquide or d.montant_engage or d.montant_estime
            deja = sum(i.valeur_acquisition for i in d.immobilisations.all())
            if deja < valeur:
                out.append({"id": d.pk, "numero": d.numero, "objet": d.objet, "reste": valeur - deja, "fournisseur": d.fournisseur.raison_sociale if d.fournisseur else None})
        return Response(out)

    @action(detail=False, methods=["get"])
    def scan(self, request):
        """Recherche d'un bien à partir du contenu d'un QR code ou d'un numéro d'inventaire."""
        code = (request.query_params.get("code") or "").strip()
        if code.upper().startswith("LANEMA|"):
            code = code.split("|", 1)[1]
        imm = self.get_queryset().filter(Q(numero__iexact=code) | Q(qr_jeton=code)).first() if code else None
        if imm is None:
            return Response({"detail": "Aucun bien ne correspond à ce code."}, status=404)
        return Response(ImmobilisationDetailSerializer(imm, context={"request": request}).data)

    @action(detail=True, methods=["get"])
    def qr(self, request, pk=None):
        return HttpResponse(services.qr_svg(self.get_object()), content_type="image/svg+xml")

    @action(detail=False, methods=["get", "post"])
    def etiquettes(self, request):
        ids = request.data.get("ids") if request.method == "POST" else request.query_params.getlist("ids")
        qs = self.get_queryset().filter(pk__in=ids) if ids else self.get_queryset().filter(statut__in=Immobilisation.ACTIFS)[:210]
        r = HttpResponse(services.etiquettes_pdf(list(qs)), content_type="application/pdf")
        r["Content-Disposition"] = 'attachment; filename="etiquettes-inventaire.pdf"'
        return r

    @action(detail=True, methods=["post"])
    def agir(self, request, pk=None):
        imm, u, d = self.get_object(), request.user, request.data
        if not est_encadrement_finance(u):
            raise PermissionDenied("Réservé au pôle financier.")
        a = d.get("action")
        if a == "affecter":
            from core.models import Direction
            from django.contrib.auth.models import User

            services.affecter(imm, u, Direction.objects.filter(pk=d.get("direction")).first(), Localisation.objects.filter(pk=d.get("localisation")).first(),
                              User.objects.filter(pk=d.get("responsable")).first(), d.get("date"), d.get("motif", ""))
        elif a == "restituer":
            services.restituer(imm, u, d.get("date"), d.get("motif", ""))
        elif a == "maintenance":
            champs = {k: d.get(k) for k in ("type_maintenance", "date_prevue", "description", "periodicite_jours") if d.get(k)}
            if d.get("prestataire"):
                champs["prestataire"] = Tiers.objects.filter(pk=d["prestataire"]).first()
            services.planifier_maintenance(imm, u, **champs)
        elif a == "depreciation":
            services.constater_depreciation(imm, u, d.get("montant") or 0, d.get("motif", ""), d.get("date"))
        elif a == "sortie":
            services.demander_sortie(imm, u, d.get("type_sortie"), d.get("date_sortie"), d.get("motif", ""), d.get("valeur_cession") or 0, d.get("acquereur", ""), request)
        else:
            raise ValidationError({"detail": "Action inconnue."})
        journaliser(request, "UPDATE", imm, changements={"action": a})
        imm.refresh_from_db()
        return Response(ImmobilisationDetailSerializer(imm, context={"request": request}).data)

    @action(detail=True, methods=["post"], url_path="pieces")
    def ajouter_piece(self, request, pk=None):
        imm = self.get_object()
        if not est_encadrement_finance(request.user):
            raise PermissionDenied("Réservé au pôle financier.")
        f = request.FILES.get("fichier")
        if f is None:
            raise ValidationError({"fichier": "Joignez un fichier."})
        if f.size > 15 * 1024 * 1024:
            raise ValidationError({"fichier": "Fichier trop volumineux (15 Mo maximum)."})
        p = PieceImmobilisation.objects.create(immobilisation=imm, fichier=f, type_piece=request.data.get("type_piece", "AUTRE"), libelle=request.data.get("libelle") or f.name[:200], ajoute_par=request.user)
        return Response(PieceSerializer(p, context={"request": request}).data, status=201)


class MaintenanceViewSet(viewsets.ModelViewSet):
    queryset = Maintenance.objects.select_related("immobilisation", "prestataire")
    serializer_class = MaintenanceSerializer
    permission_classes = [PatrimoineLecture]
    http_method_names = ["get", "post", "head", "options"]

    def get_queryset(self):
        qs, p = super().get_queryset(), self.request.query_params
        for k, c in (("statut", "statut"), ("immobilisation", "immobilisation_id"), ("type", "type_maintenance")):
            if p.get(k):
                qs = qs.filter(**{c: p[k]})
        return qs

    def create(self, request, *args, **kwargs):
        raise ValidationError({"detail": "Planifiez la maintenance depuis la fiche du bien."})

    @action(detail=True, methods=["post"])
    def demarrer(self, request, pk=None):
        m = services.demarrer_maintenance(self.get_object(), request.user, request.data.get("date"))
        journaliser(request, "UPDATE", m, changements={"statut": m.statut})
        return Response(self.get_serializer(m).data)

    @action(detail=True, methods=["post"])
    def terminer(self, request, pk=None):
        m = services.terminer_maintenance(self.get_object(), request.user, request.data.get("cout") or 0, request.data.get("date"))
        journaliser(request, "UPDATE", m, changements={"statut": m.statut, "cout": str(m.cout)})
        return Response(self.get_serializer(m).data)


class SortieViewSet(viewsets.ReadOnlyModelViewSet):
    queryset = SortiePatrimoine.objects.select_related("immobilisation", "demande_par", "ecriture")
    serializer_class = SortieSerializer
    permission_classes = [ComptabilisationPermission]

    def get_queryset(self):
        qs = super().get_queryset()
        if self.request.query_params.get("statut"):
            qs = qs.filter(statut=self.request.query_params["statut"])
        return qs

    @action(detail=True, methods=["post"])
    def comptabiliser(self, request, pk=None):
        if not est_comptable(request.user):
            raise PermissionDenied("Seul l'Agent comptable comptabilise les sorties.")
        s = self.get_object()
        e = services.comptabiliser_sortie(s, request.user)
        journaliser(request, "UPDATE", s, changements={"ecriture": e.numero or "brouillon"})
        return Response(self.get_serializer(SortiePatrimoine.objects.get(pk=s.pk)).data)


class AmortissementView(APIView):
    """GET : dotations de l'exercice. POST {action: calculer | comptabiliser}."""

    permission_classes = [ComptabilisationPermission]

    def get(self, request):
        ex = exercice_demande(request)
        lignes = LigneAmortissement.objects.filter(exercice=ex).select_related("immobilisation", "immobilisation__categorie", "ecriture")
        from django.db.models import Sum

        tot = lignes.aggregate(d=Sum("dotation"))["d"] or 0
        return Response({"exercice": ex.pk, "total_dotation": tot, "lignes": LigneAmortissementSerializer(lignes, many=True).data})

    def post(self, request):
        ex = exercice_demande(request)
        a = request.data.get("action")
        if a == "calculer":
            if not est_encadrement_finance(request.user):
                raise PermissionDenied("Réservé à l'encadrement du pôle financier.")
            if ex.statut in ("CLOS", "VERROUILLE"):
                raise ValidationError({"detail": "Cet exercice est clos."})
            n = services.calculer_dotations(ex, request.user)
            journaliser(request, "UPDATE", ex, changements={"dotations_calculees": n})
            return Response({"calculees": n})
        if a == "comptabiliser":
            if not est_comptable(request.user):
                raise PermissionDenied("Seul l'Agent comptable comptabilise les dotations.")
            e, n = services.comptabiliser_dotations(ex, request.user)
            journaliser(request, "UPDATE", ex, changements={"ecriture": e.pk, "lignes": n})
            return Response({"ecriture": e.pk, "lignes": n})
        raise ValidationError({"detail": "Action inconnue."})


class InventaireViewSet(viewsets.ModelViewSet):
    queryset = Inventaire.objects.select_related("direction", "localisation")
    serializer_class = InventaireSerializer
    permission_classes = [InventairePermission]
    http_method_names = ["get", "post", "head", "options"]

    def create(self, request, *args, **kwargs):
        if not est_encadrement_finance(request.user):
            raise PermissionDenied("Réservé à l'encadrement du pôle financier.")
        ser = self.get_serializer(data=request.data)
        ser.is_valid(raise_exception=True)
        v = ser.validated_data
        inv = services.ouvrir_inventaire(request.user, v["libelle"], v.get("exercice") or exercice_demande(request), v.get("date_inventaire"), v.get("direction"), v.get("localisation"))
        journaliser(request, "CREATE", inv, changements={"biens": inv.lignes.count()})
        return Response(self.get_serializer(inv).data, status=201)

    @action(detail=True, methods=["get"])
    def lignes(self, request, pk=None):
        inv = self.get_object()
        qs = inv.lignes.select_related("immobilisation", "immobilisation__localisation", "localisation_constatee", "verifie_par")
        if request.query_params.get("constat"):
            qs = qs.filter(constat=request.query_params["constat"])
        return Response(LigneInventaireSerializer(qs, many=True).data)

    @action(detail=True, methods=["post"])
    def pointer(self, request, pk=None):
        d = request.data
        imm = Immobilisation.objects.filter(pk=d.get("immobilisation")).first() if d.get("immobilisation") else None
        loc = Localisation.objects.filter(pk=d.get("localisation")).first() if d.get("localisation") else None
        ligne = services.pointer(self.get_object(), request.user, imm, d.get("code"), d.get("constat", "PRESENT"), loc, d.get("observation", ""))
        return Response(LigneInventaireSerializer(ligne).data)

    @action(detail=True, methods=["post"])
    def cloturer(self, request, pk=None):
        if not est_encadrement_finance(request.user):
            raise PermissionDenied("Réservé à l'encadrement du pôle financier.")
        inv = services.cloturer_inventaire(self.get_object(), request.user, bool(request.data.get("forcer")))
        journaliser(request, "UPDATE", inv, changements={"statut": "CLOS"})
        return Response(self.get_serializer(inv).data)

    @action(detail=True, methods=["post"], url_path="regulariser")
    def regulariser(self, request, pk=None):
        if not est_encadrement_finance(request.user):
            raise PermissionDenied("Réservé à l'encadrement du pôle financier.")
        ligne = _get(LigneInventaire, request.data.get("ligne"), "Ligne introuvable.")
        if ligne.inventaire_id != self.get_object().pk:
            raise ValidationError({"detail": "Ligne d'un autre inventaire."})
        return Response(LigneInventaireSerializer(services.regulariser_ligne(ligne, request.user)).data)


class DashboardView(APIView):
    permission_classes = [PatrimoineLecture]

    def get(self, request):
        ex = exercice_demande(request)
        return Response(services.dashboard(ex)) if ex else Response({"detail": "Aucun exercice."}, status=404)


class AlertesView(APIView):
    permission_classes = [PatrimoineLecture]

    def get(self, request):
        return Response(services.alertes())


class EtatsView(APIView):
    """États patrimoniaux : registre à une date, tableau par catégorie, mouvements de l'exercice. `?fmt=xlsx` pour l'export."""

    permission_classes = [PatrimoineLecture]

    def get(self, request, etat):
        ex = exercice_demande(request)
        p = request.query_params
        if etat == "registre":
            au = timezone.datetime.fromisoformat(p["au"]).date() if p.get("au") else timezone.localdate()
            rows = services.registre(au, categorie_id=p.get("categorie"), direction_id=p.get("direction"), localisation_id=p.get("localisation"), statut=p.get("statut"))
            if p.get("fmt") == "xlsx":
                return exports.reponse_xlsx(exports.registre_xlsx(rows, au), f"registre-immobilisations-{au}.xlsx")
            return Response({"au": au, "lignes": rows})
        if etat == "categories":
            rows = services.etat_par_categorie(ex)
            if p.get("fmt") == "xlsx":
                return exports.reponse_xlsx(exports.categories_xlsx(rows, ex), f"etat-patrimonial-{ex.code}.xlsx")
            return Response({"exercice": ex.pk, "lignes": rows})
        if etat == "mouvements":
            qs = Immobilisation.objects.filter(mouvements__date_mouvement__range=(ex.date_debut, ex.date_fin)).distinct()
            from .models import Mouvement

            mv = Mouvement.objects.filter(date_mouvement__range=(ex.date_debut, ex.date_fin)).select_related("immobilisation", "direction", "localisation", "par")
            return Response({"exercice": ex.pk, "lignes": [{"numero": m.immobilisation.numero, "designation": m.immobilisation.designation, **MouvementSerializer(m).data} for m in mv], "biens": qs.count()})
        raise ValidationError({"detail": "État inconnu."})


class ParametresView(APIView):
    permission_classes = [PatrimoineLecture]

    def get(self, request):
        from referentiels.services import get_parametre

        return Response({c: get_parametre(c) for c in ("patrimoine_seuil_capitalisation", "patrimoine_alerte_jours", "patrimoine_inventaire_mois")})
