import io
from datetime import date
from decimal import Decimal

from django.db.models import Count, Q, Sum
from django.http import HttpResponse
from rest_framework import permissions, status, viewsets
from rest_framework.decorators import action
from rest_framework.exceptions import PermissionDenied, ValidationError
from rest_framework.parsers import FormParser, JSONParser, MultiPartParser
from rest_framework.response import Response
from rest_framework.views import APIView

from referentiels.models import Tiers
from referentiels.permissions import est_encadrement_finance, est_membre_finance
from workflow.audit import AuditMixin, journaliser

from . import services
from .models import DepenseRecurrente, DossierDepense, PieceDossier, TransmissionAC
from .serializers import (
    DossierDetailSerializer, DossierSerializer, PieceSerializer, RecurrenteSerializer, TransmissionSerializer,
)


class DossierPermission(permissions.BasePermission):
    """Tout agent rattaché à une direction peut exprimer et suivre ses besoins ; le pôle financier voit tout."""

    def has_permission(self, request, view):
        u = request.user
        if not (u and u.is_authenticated):
            return False
        if est_membre_finance(u):
            return True
        p = getattr(u, "profile", None)
        return bool(p and p.direction_id)


class PoleFinancier(permissions.BasePermission):
    def has_permission(self, request, view):
        if request.method in permissions.SAFE_METHODS:
            return est_membre_finance(request.user)
        return est_encadrement_finance(request.user)


def _d(v):
    """Décimal depuis une valeur JSON (None accepté)."""
    if v in (None, ""):
        return None
    try:
        return Decimal(str(v))
    except Exception:
        raise ValidationError({"montant": "Montant invalide."})


def _jour(v):
    if not v:
        return None
    try:
        return date.fromisoformat(str(v)[:10])
    except ValueError:
        raise ValidationError({"date": "Date invalide (format AAAA-MM-JJ)."})


class DossierViewSet(viewsets.ModelViewSet):
    queryset = DossierDepense.objects.select_related("direction", "demandeur", "ligne", "fournisseur", "transmission").prefetch_related("historique", "pieces")
    permission_classes = [DossierPermission]
    parser_classes = [JSONParser, FormParser, MultiPartParser]

    def get_serializer_class(self):
        return DossierDetailSerializer if self.action == "retrieve" else DossierSerializer

    def get_queryset(self):
        qs, u, p = super().get_queryset(), self.request.user, self.request.query_params
        if not est_membre_finance(u):
            prof = u.profile
            cond = Q(demandeur=u)
            if services.est_responsable(u):
                cond |= Q(direction_id=prof.direction_id)
            qs = qs.filter(cond)
        for param, champ in (("statut", "statut"), ("exercice", "exercice_id"), ("direction", "direction_id"), ("type", "type_depense")):
            if p.get(param):
                qs = qs.filter(**{champ: p[param]})
        if p.get("mine") == "1":
            qs = qs.filter(demandeur=u)
        if p.get("search"):
            qs = qs.filter(Q(objet__icontains=p["search"]) | Q(numero__icontains=p["search"]) | Q(fournisseur__raison_sociale__icontains=p["search"]))
        return qs

    def list(self, request, *args, **kwargs):
        qs = self.filter_queryset(self.get_queryset())
        if request.query_params.get("a_traiter") == "1":
            ids = [d.id for d in qs if any(a["code"] not in ("ajouter_piece", "annuler") for a in services.actions_possibles(request.user, d))]
            qs = qs.filter(id__in=ids)
        return Response(self.get_serializer(qs[:500], many=True).data)

    def create(self, request, *args, **kwargs):
        ser = self.get_serializer(data=request.data)
        ser.is_valid(raise_exception=True)
        d = services.creer_dossier(request.user, **ser.validated_data)
        journaliser(request, "CREATE", d, changements={"montant_estime": str(d.montant_estime), "type": d.type_depense})
        return Response(DossierDetailSerializer(d, context=self.get_serializer_context()).data, status=status.HTTP_201_CREATED)

    def _modifiable(self, d, user):
        if d.statut != "BROUILLON":
            raise ValidationError({"detail": "Seul un brouillon est modifiable."})
        if d.demandeur_id != user.pk and not est_encadrement_finance(user):
            raise PermissionDenied("Seul le demandeur peut modifier ce dossier.")

    def partial_update(self, request, *args, **kwargs):
        d = self.get_object()
        self._modifiable(d, request.user)
        ser = self.get_serializer(d, data=request.data, partial=True)
        ser.is_valid(raise_exception=True)
        for champ in ("direction", "exercice"):
            ser.validated_data.pop(champ, None)  # non modifiables après création
        if ser.validated_data.get("marche") is not None:
            from procurement.services import verifier_depense

            verifier_depense(ser.validated_data["marche"], ser.validated_data.get("montant_estime", d.montant_estime), dossier=d)
        ser.save()
        journaliser(request, "UPDATE", d, changements={k: str(v) for k, v in ser.validated_data.items()})
        return Response(DossierDetailSerializer(d, context=self.get_serializer_context()).data)

    def update(self, request, *args, **kwargs):
        return self.partial_update(request, *args, **kwargs)

    def destroy(self, request, *args, **kwargs):
        d = self.get_object()
        self._modifiable(d, request.user)
        journaliser(request, "DELETE", d, changements={"numero": d.numero})
        d.delete()
        return Response(status=status.HTTP_204_NO_CONTENT)

    # ----- Étapes du workflow -----
    @action(detail=True, methods=["post"])
    def agir(self, request, pk=None):
        d = self.get_object()
        u, p = request.user, request.data
        code = p.get("action")
        if code not in {a["code"] for a in services.actions_possibles(u, d)} or code == "ajouter_piece":
            raise PermissionDenied("Action non autorisée dans l'état actuel du dossier ou pour votre rôle.")
        if code == "soumettre":
            services.soumettre(d, u, request)
        elif code == "reouvrir":
            services.reouvrir(d, u)
        elif code == "engager":
            ligne = None
            if p.get("ligne"):
                from budget.models import LigneBudgetaire
                ligne = LigneBudgetaire.objects.filter(pk=p["ligne"]).first()
                if ligne is None:
                    raise ValidationError({"ligne": "Ligne budgétaire introuvable."})
            services.engager(d, u, ligne, _d(p.get("montant")))
        elif code == "commander":
            services.commander(d, u, Tiers.objects.filter(pk=p.get("fournisseur")).first(), p.get("reference", ""), _jour(p.get("date_commande")), _jour(p.get("date_livraison_prevue")))
        elif code == "certifier":
            services.certifier(d, u, _jour(p.get("date")), _d(p.get("montant")), p.get("commentaire", ""))
        elif code == "liquider":
            services.liquider(d, u, p.get("facture_numero", ""), _jour(p.get("facture_date")), _d(p.get("montant")))
        elif code == "ordonnancer":
            services.ordonnancer(d, u, request)
        elif code == "prendre_en_charge":
            services.prendre_en_charge(d, u)
        elif code == "rejeter_ac":
            services.rejeter_ac(d, u, p.get("motif", ""))
        elif code == "reprendre":
            services.reprendre(d, u, p.get("commentaire", ""))
        elif code == "payer":
            services.payer(d, u, _jour(p.get("date")), p.get("reference", ""), _d(p.get("montant")))
        elif code == "annuler":
            services.annuler(d, u, p.get("motif", ""))
        journaliser(request, "OTHER", d, changements={"action": code})
        d.refresh_from_db()
        return Response(DossierDetailSerializer(d, context=self.get_serializer_context()).data)

    @action(detail=False, methods=["post"])
    def transmettre(self, request):
        if not est_encadrement_finance(request.user):
            raise PermissionDenied("La transmission à l'Agence comptable relève du pôle financier.")
        ids = request.data.get("dossiers") or []
        dossiers = list(DossierDepense.objects.filter(pk__in=ids))
        if len(dossiers) != len(set(ids)):
            raise ValidationError({"detail": "Dossier introuvable."})
        t = services.transmettre(dossiers, request.user, request.data.get("observation", ""), _jour(request.data.get("date")))
        journaliser(request, "OTHER", t, modele="expenses.TransmissionAC", changements={"dossiers": ids})
        return Response(TransmissionSerializer(t).data, status=status.HTTP_201_CREATED)

    # ----- Pièces justificatives -----
    @action(detail=True, methods=["post"], url_path="pieces")
    def ajouter_piece(self, request, pk=None):
        d = self.get_object()
        if "ajouter_piece" not in {a["code"] for a in services.actions_possibles(request.user, d)}:
            raise PermissionDenied("Vous ne pouvez pas ajouter de pièce à ce dossier.")
        f = request.FILES.get("fichier")
        if f is None:
            raise ValidationError({"fichier": "Aucun fichier reçu."})
        if f.size > 15 * 1024 * 1024:
            raise ValidationError({"fichier": "Fichier trop volumineux (15 Mo maximum)."})
        t = request.data.get("type_piece", "AUTRE")
        if t not in dict(PieceDossier.TYPE_CHOICES):
            raise ValidationError({"type_piece": "Type de pièce invalide."})
        piece = PieceDossier.objects.create(dossier=d, fichier=f, type_piece=t, libelle=request.data.get("libelle", "")[:200], ajoute_par=request.user)
        services.hist(d, "PIECE", f"Pièce ajoutée : {piece.get_type_piece_display()}", request.user, piece.libelle)
        return Response(PieceSerializer(piece, context={"request": request}).data, status=status.HTTP_201_CREATED)

    @action(detail=True, methods=["delete"], url_path=r"pieces/(?P<piece_id>\d+)")
    def supprimer_piece(self, request, pk=None, piece_id=None):
        d = self.get_object()
        piece = d.pieces.filter(pk=piece_id).first()
        if piece is None:
            return Response(status=404)
        if piece.ajoute_par_id != request.user.pk and not est_encadrement_finance(request.user):
            raise PermissionDenied("Vous ne pouvez supprimer que vos propres pièces.")
        if d.statut in ("PAYE", "ANNULE"):
            raise ValidationError({"detail": "Les pièces d'un dossier clos sont conservées."})
        piece.fichier.delete(save=False)
        piece.delete()
        return Response(status=204)

    # ----- États -----
    @action(detail=False, methods=["get"])
    def etat(self, request):
        if not est_membre_finance(request.user):
            raise PermissionDenied("Réservé au pôle financier.")
        qs = DossierDepense.objects.exclude(statut__in=("ANNULE",))
        if request.query_params.get("exercice"):
            qs = qs.filter(exercice_id=request.query_params["exercice"])
        sums = qs.aggregate(estime=Sum("montant_estime"), engage=Sum("montant_engage"), liquide=Sum("montant_liquide"), ordonne=Sum("montant_ordonnance"), paye=Sum("montant_paye"))
        libelles = dict(DossierDepense.STATUT_CHOICES)
        par_statut = [{"statut": s["statut"], "libelle": libelles[s["statut"]], "nombre": s["n"], "montant": s["m"]}
                      for s in qs.values("statut").annotate(n=Count("id"), m=Sum("montant_estime")).order_by("-n")]
        par_dir = list(qs.values("direction__nom").annotate(nombre=Count("id"), engage=Sum("montant_engage"), paye=Sum("montant_paye")).order_by("-engage"))
        types = dict(DossierDepense._meta.get_field("type_depense").choices)
        par_type = [{"type": t["type_depense"], "libelle": types[t["type_depense"]], "nombre": t["n"], "engage": t["e"]}
                    for t in qs.values("type_depense").annotate(n=Count("id"), e=Sum("montant_engage"))]
        delais = [(d.date_paiement - d.created_at.date()).days for d in qs.filter(statut="PAYE", date_paiement__isnull=False).only("created_at", "date_paiement")]
        return Response({
            "totaux": sums, "nombre": qs.count(), "par_statut": par_statut, "par_direction": [{"direction": x["direction__nom"], **{k: v for k, v in x.items() if k != "direction__nom"}} for x in par_dir],
            "par_type": par_type, "delai_moyen_paiement_jours": round(sum(delais) / len(delais), 1) if delais else None,
            "en_attente_ac": qs.filter(statut__in=("TRANSMIS_AC", "PRIS_EN_CHARGE")).count(),
            "rejets_ac": qs.filter(statut="REJETE_AC").count(),
            "a_transmettre": qs.filter(statut="ORDONNANCE").count(),
        })

    @action(detail=False, methods=["get"])
    def export(self, request):
        if not est_membre_finance(request.user):
            raise PermissionDenied("Réservé au pôle financier.")
        from openpyxl import Workbook
        from openpyxl.styles import Alignment, Font, PatternFill

        qs = self.filter_queryset(self.get_queryset())
        wb = Workbook()
        ws = wb.active
        ws.title = "État des dépenses"
        ws.append(["N°", "Type", "Objet", "Direction", "Demandeur", "Statut", "Ligne", "Fournisseur", "Estimé", "Engagé", "Liquidé", "Ordonnancé", "Payé"])
        for c in ws[1]:
            c.font, c.fill, c.alignment = Font(bold=True, color="FFFFFF"), PatternFill("solid", fgColor="1F3A5F"), Alignment(horizontal="center", wrap_text=True)
        f = lambda v: float(v) if v is not None else None
        for d in qs:
            ws.append([d.numero, d.get_type_depense_display(), d.objet, d.direction.nom, d.demandeur.get_full_name() or d.demandeur.username, d.get_statut_display(),
                       d.ligne.code if d.ligne else "", d.fournisseur.raison_sociale if d.fournisseur else "", f(d.montant_estime), f(d.montant_engage), f(d.montant_liquide), f(d.montant_ordonnance), f(d.montant_paye)])
        for row in ws.iter_rows(min_row=2, min_col=9, max_col=13):
            for c in row:
                c.number_format = "#,##0"
        for i, w in enumerate([18, 20, 44, 34, 24, 26, 18, 28, 15, 15, 15, 15, 15], start=1):
            ws.column_dimensions[ws.cell(row=1, column=i).column_letter].width = w
        ws.freeze_panes = "A2"
        buf = io.BytesIO()
        wb.save(buf)
        journaliser(request, "OTHER", modele="expenses.DossierDepense", objet_repr="Export de l'état des dépenses")
        rep = HttpResponse(buf.getvalue(), content_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")
        rep["Content-Disposition"] = 'attachment; filename="etat_des_depenses.xlsx"'
        return rep


class TransmissionViewSet(viewsets.ReadOnlyModelViewSet):
    queryset = TransmissionAC.objects.select_related("transmis_par").prefetch_related("dossiers")
    serializer_class = TransmissionSerializer
    permission_classes = [PoleFinancier]

    def get_queryset(self):
        qs = super().get_queryset()
        if self.request.query_params.get("exercice"):
            qs = qs.filter(exercice_id=self.request.query_params["exercice"])
        return qs


class RecurrenteViewSet(AuditMixin, viewsets.ModelViewSet):
    queryset = DepenseRecurrente.objects.select_related("direction", "demandeur", "fournisseur", "ligne")
    serializer_class = RecurrenteSerializer
    permission_classes = [PoleFinancier]

    @action(detail=False, methods=["post"])
    def generer(self, request):
        crees = services.generer_recurrentes()
        journaliser(request, "OTHER", modele="expenses.DepenseRecurrente", objet_repr="Génération des dépenses récurrentes", changements={"crees": len(crees)})
        return Response({"crees": len(crees), "dossiers": [d.numero for d in crees]})


class LignesDisponiblesView(APIView):
    """Lignes budgétaires proposées dans le formulaire de demande : celles de la direction du
    demandeur (toutes pour le pôle financier, avec le crédit disponible)."""

    permission_classes = [DossierPermission]

    def get(self, request):
        from budget.models import LigneBudgetaire
        from budget.services import situation_lignes
        from referentiels.models import ExerciceBudgetaire

        ex = ExerciceBudgetaire.objects.filter(pk=request.query_params.get("exercice")).first() or services.exercice_en_cours()
        qs = LigneBudgetaire.objects.filter(exercice=ex, actif=True)
        fin = est_membre_finance(request.user)
        if not fin:
            qs = qs.filter(direction_id=request.user.profile.direction_id)
        if fin:
            return Response([{"id": l["id"], "code": l["code"], "libelle": l["libelle"], "direction_nom": l["direction_nom"], "nature": l["nature"],
                              "disponible": l["disponible"]} for l in situation_lignes(ex, qs)])
        return Response([{"id": l.id, "code": l.code, "libelle": l.libelle, "direction_nom": l.direction.nom, "nature": l.nature} for l in qs.select_related("direction")])
