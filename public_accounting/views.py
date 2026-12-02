from datetime import date
from decimal import Decimal

from django.db.models import Q
from django.http import HttpResponse
from django.utils import timezone
from rest_framework import status, viewsets
from rest_framework.decorators import action
from rest_framework.exceptions import PermissionDenied, ValidationError
from rest_framework.parsers import FormParser, JSONParser, MultiPartParser
from rest_framework.response import Response
from rest_framework.views import APIView

from comptabilite_ecritures.models import CompteComptable, JournalComptable
from comptabilite_tresorerie.models import MouvementBancaire
from referentiels.models import ExerciceBudgetaire
from referentiels.permissions import est_membre_finance
from revenue.models import TitreRecette
from treasury.permissions import est_comptable
from workflow.audit import AuditMixin, journaliser

from . import exports, services
from .models import AnnexeCompteFinancier, CompteFinancier, Ecriture, ParametrageComptable, PeriodeComptable, PoursuiteRecouvrement
from .permissions import LectureComptabilite
from .serializers import (
    AnnexeSerializer, CompteFinancierSerializer, EcritureDetailSerializer, EcritureSerializer, ParametrageSerializer, PeriodeSerializer, PoursuiteSerializer,
    TransmissionCFSerializer,
)

XLSX = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"


def _jour(v, defaut=None):
    if not v:
        return defaut
    try:
        return date.fromisoformat(str(v)[:10])
    except ValueError:
        raise ValidationError({"date": "Date invalide (format AAAA-MM-JJ)."})


def _exercice(request):
    eid = request.query_params.get("exercice") or request.data.get("exercice")
    ex = ExerciceBudgetaire.objects.filter(pk=eid).first() if eid else ExerciceBudgetaire.objects.filter(est_courant=True).first()
    if ex is None:
        raise ValidationError({"detail": "Aucun exercice."})
    return ex


class PeriodeViewSet(viewsets.ReadOnlyModelViewSet):
    queryset = PeriodeComptable.objects.select_related("exercice", "cloturee_par")
    serializer_class = PeriodeSerializer
    permission_classes = [LectureComptabilite]

    def get_queryset(self):
        qs = super().get_queryset()
        if self.request.query_params.get("exercice"):
            qs = qs.filter(exercice_id=self.request.query_params["exercice"])
        return qs

    def list(self, request, *args, **kwargs):
        ex = _exercice(request)
        services.ensure_periodes(ex)
        return Response(self.get_serializer(self.get_queryset().filter(exercice=ex), many=True).data)

    @action(detail=True, methods=["post"])
    def cloturer(self, request, pk=None):
        p = services.cloturer_periode(request.user, self.get_object())
        journaliser(request, "CLOSE", p, modele="public_accounting.PeriodeComptable", changements={"periode": p.code})
        return Response(self.get_serializer(p).data)

    @action(detail=True, methods=["post"])
    def rouvrir(self, request, pk=None):
        p = services.rouvrir_periode(request.user, self.get_object())
        journaliser(request, "OPEN", p, modele="public_accounting.PeriodeComptable", changements={"periode": p.code})
        return Response(self.get_serializer(p).data)


class ParametrageViewSet(AuditMixin, viewsets.ModelViewSet):
    queryset = ParametrageComptable.objects.select_related("compte")
    serializer_class = ParametrageSerializer
    permission_classes = [LectureComptabilite]
    http_method_names = ["get", "patch", "head", "options"]


class EcritureViewSet(viewsets.ModelViewSet):
    queryset = Ecriture.objects.select_related("journal", "periode", "cree_par", "valide_par").prefetch_related("lignes__compte", "lignes__tiers", "extournes")
    permission_classes = [LectureComptabilite]

    def get_serializer_class(self):
        return EcritureDetailSerializer if self.action == "retrieve" else EcritureSerializer

    def get_queryset(self):
        qs, p = super().get_queryset(), self.request.query_params
        for param, champ in (("statut", "statut"), ("journal", "journal__code"), ("periode", "periode_id"), ("origine", "origine"), ("exercice", "periode__exercice_id")):
            if p.get(param):
                qs = qs.filter(**{champ: p[param]})
        if p.get("du"):
            qs = qs.filter(date_ecriture__gte=p["du"])
        if p.get("au"):
            qs = qs.filter(date_ecriture__lte=p["au"])
        if p.get("search"):
            qs = qs.filter(Q(libelle__icontains=p["search"]) | Q(numero__icontains=p["search"]) | Q(reference_piece__icontains=p["search"]))
        return qs

    def list(self, request, *args, **kwargs):
        return Response(self.get_serializer(self.filter_queryset(self.get_queryset())[:500], many=True).data)

    def _journal(self, data):
        j = JournalComptable.objects.filter(pk=data.get("journal")).first() if data.get("journal") else None
        if data.get("journal") and j is None:
            raise ValidationError({"journal": "Journal introuvable."})
        return j

    def create(self, request, *args, **kwargs):
        d = request.data
        j = self._journal(d)
        if j is None:
            raise ValidationError({"journal": "Le journal est obligatoire."})
        e = services.creer_ecriture(request.user, journal=j, date_ecriture=_jour(d.get("date_ecriture"), timezone.localdate()), libelle=d.get("libelle", ""), lignes=d.get("lignes") or [],
                                    reference_piece=d.get("reference_piece", ""))
        journaliser(request, "CREATE", e, changements={"libelle": e.libelle, "montant": str(e.total_debit)})
        return Response(EcritureDetailSerializer(e, context=self.get_serializer_context()).data, status=status.HTTP_201_CREATED)

    def partial_update(self, request, *args, **kwargs):
        e, d = self.get_object(), request.data
        e = services.modifier_ecriture(request.user, e, journal=self._journal(d), date_ecriture=_jour(d.get("date_ecriture")), libelle=d.get("libelle"), lignes=d.get("lignes"),
                                       reference_piece=d.get("reference_piece"))
        journaliser(request, "UPDATE", e)
        return Response(EcritureDetailSerializer(e, context=self.get_serializer_context()).data)

    def update(self, request, *args, **kwargs):
        return self.partial_update(request, *args, **kwargs)

    def destroy(self, request, *args, **kwargs):
        e = self.get_object()
        journaliser(request, "DELETE", None, modele="public_accounting.Ecriture", objet_id=e.pk, objet_repr=str(e))
        services.supprimer_ecriture(e)
        return Response(status=204)

    @action(detail=True, methods=["post"])
    def valider(self, request, pk=None):
        e = services.valider_ecriture(request.user, self.get_object())
        journaliser(request, "VALIDATE", e, changements={"numero": e.numero})
        return Response(EcritureDetailSerializer(e, context=self.get_serializer_context()).data)

    @action(detail=False, methods=["post"], url_path="valider-lot")
    def valider_lot(self, request):
        ok, erreurs = services.valider_lot(request.user, request.data.get("ids") or [])
        journaliser(request, "VALIDATE", modele="public_accounting.Ecriture", objet_repr="Validation en lot", changements={"validees": ok, "erreurs": len(erreurs)})
        return Response({"validees": ok, "erreurs": erreurs})

    @action(detail=True, methods=["post"])
    def extourner(self, request, pk=None):
        e = services.extourner(request.user, self.get_object(), _jour(request.data.get("date")), request.data.get("libelle"))
        journaliser(request, "CREATE", e, changements={"extourne_de": e.extourne_de.numero})
        return Response(EcritureDetailSerializer(e, context=self.get_serializer_context()).data, status=status.HTTP_201_CREATED)

    @action(detail=False, methods=["post"])
    def generer(self, request):
        """Génère en brouillon les écritures des événements des lots 3, 4 et 5 non encore comptabilisés."""
        rapport = services.generer_auto(request.user, _jour(request.data.get("jusqu_a")))
        journaliser(request, "OTHER", modele="public_accounting.Ecriture", objet_repr="Génération automatique des écritures", changements={"creees": rapport["creees"], "ignorees": len(rapport["ignorees"])})
        return Response(rapport)


class JournalView(APIView):
    permission_classes = [LectureComptabilite]

    def get(self, request):
        du, au = _jour(request.query_params.get("du"), date(timezone.localdate().year, 1, 1)), _jour(request.query_params.get("au"), timezone.localdate())
        ecritures = services.journal_general(request.query_params.get("journal"), du, au, request.query_params.get("statut", "VALIDEE") or None)
        if request.query_params.get("fmt") == "xlsx":
            rep = HttpResponse(exports.journal_xlsx(ecritures), content_type=XLSX)
            rep["Content-Disposition"] = 'attachment; filename="journal_general.xlsx"'
            return rep
        return Response(EcritureDetailSerializer(ecritures[:300], many=True, context={"request": request}).data)


class GrandLivreView(APIView):
    permission_classes = [LectureComptabilite]

    def get(self, request):
        compte = CompteComptable.objects.filter(pk=request.query_params.get("compte")).first()
        if compte is None:
            raise ValidationError({"compte": "Choisissez un compte."})
        ex = _exercice(request)
        du, au = _jour(request.query_params.get("du"), ex.date_debut), _jour(request.query_params.get("au"), min(ex.date_fin, timezone.localdate()))
        g = services.grand_livre(compte, du, au, request.query_params.get("tiers") or None)
        if request.query_params.get("fmt") == "xlsx":
            rep = HttpResponse(exports.grand_livre_xlsx(g), content_type=XLSX)
            rep["Content-Disposition"] = f'attachment; filename="grand_livre_{compte.numero}.xlsx"'
            return rep
        return Response(g)


class BalanceView(APIView):
    permission_classes = [LectureComptabilite]

    def get(self, request):
        ex = _exercice(request)
        du, au = _jour(request.query_params.get("du"), ex.date_debut), _jour(request.query_params.get("au"), min(ex.date_fin, timezone.localdate()))
        b = services.balance(du, au, request.query_params.get("classe") or None)
        if request.query_params.get("fmt") == "xlsx":
            rep = HttpResponse(exports.balance_xlsx(b), content_type=XLSX)
            rep["Content-Disposition"] = 'attachment; filename="balance_generale.xlsx"'
            return rep
        return Response(b)


class LettrageView(APIView):
    permission_classes = [LectureComptabilite]

    def get(self, request):
        """Lignes non lettrées d'un compte (et d'un tiers) à rapprocher."""
        from .models import LigneEcriture

        qs = LigneEcriture.objects.select_related("ecriture", "tiers").filter(compte_id=request.query_params.get("compte"), ecriture__statut="VALIDEE", lettrage="")
        if request.query_params.get("tiers"):
            qs = qs.filter(tiers_id=request.query_params["tiers"])
        return Response([{"id": l.id, "date": l.ecriture.date_ecriture, "numero": l.ecriture.numero, "libelle": l.libelle or l.ecriture.libelle, "tiers": l.tiers_id,
                          "tiers_nom": l.tiers.raison_sociale if l.tiers else None, "debit": l.debit, "credit": l.credit} for l in qs.order_by("ecriture__date_ecriture", "id")[:300]])

    def post(self, request):
        code = request.data.get("action")
        if code == "lettrer":
            lettre = services.lettrer(request.user, request.data.get("lignes") or [])
            journaliser(request, "OTHER", modele="public_accounting.LigneEcriture", objet_repr=f"Lettrage {lettre}", changements={"lignes": request.data.get("lignes")})
            return Response({"lettrage": lettre})
        if code == "delettrer":
            return Response({"lignes": services.delettrer(request.data.get("compte"), request.data.get("lettrage"))})
        if code == "auto":
            compte = CompteComptable.objects.filter(pk=request.data.get("compte")).first()
            if compte is None:
                raise ValidationError({"compte": "Compte introuvable."})
            return Response({"lettrages": services.lettrage_auto(request.user, compte)})
        raise ValidationError({"action": "Action inconnue."})


class BalanceAuxiliaireView(APIView):
    permission_classes = [LectureComptabilite]

    def get(self, request):
        t = request.query_params.get("type", "FOURNISSEUR")
        if t not in ("FOURNISSEUR", "CLIENT"):
            raise ValidationError({"type": "FOURNISSEUR ou CLIENT."})
        return Response(services.balance_auxiliaire(t, _jour(request.query_params.get("au"))))


class JustificationView(APIView):
    permission_classes = [LectureComptabilite]

    def get(self, request):
        return Response(services.justification(_jour(request.query_params.get("au"))))


class ControleDossiersView(APIView):
    permission_classes = [LectureComptabilite]

    def get(self, request):
        return Response(services.controle_dossiers())


class PoursuiteViewSet(viewsets.ModelViewSet):
    queryset = PoursuiteRecouvrement.objects.select_related("titre", "titre__tiers", "par")
    serializer_class = PoursuiteSerializer
    permission_classes = [LectureComptabilite]
    http_method_names = ["get", "post", "head", "options"]

    def get_queryset(self):
        qs = super().get_queryset()
        if self.request.query_params.get("titre"):
            qs = qs.filter(titre_id=self.request.query_params["titre"])
        return qs

    def create(self, request, *args, **kwargs):
        t = TitreRecette.objects.filter(pk=request.data.get("titre")).first()
        if t is None:
            raise ValidationError({"titre": "Titre introuvable."})
        p = services.enregistrer_poursuite(request.user, t, request.data.get("etape"), request.data.get("observation", ""), _jour(request.data.get("date_etape")))
        journaliser(request, "CREATE", p, changements={"titre": t.numero, "etape": p.etape})
        return Response(self.get_serializer(p).data, status=status.HTTP_201_CREATED)

    @action(detail=False, methods=["get"])
    def candidats(self, request):
        """Titres impayés (échus, non soldés) sur lesquels des poursuites peuvent être engagées."""
        from revenue.serializers import TitreSerializer
        from revenue.services import titres_echus

        return Response(TitreSerializer(sorted(titres_echus(), key=lambda t: t.date_echeance), many=True, context={"request": request}).data)


class ClotureExerciceView(APIView):
    permission_classes = [LectureComptabilite]

    def post(self, request):
        ex = _exercice(request)
        res = services.cloturer_exercice(request.user, ex, bool(request.data.get("confirmer")))
        journaliser(request, "CLOSE", ex, changements={"resultat": str(res["resultat"]), "a_nouveaux": res["a_nouveaux"]})
        return Response(res)


class CompteFinancierView(APIView):
    permission_classes = [LectureComptabilite]
    parser_classes = [JSONParser, FormParser, MultiPartParser]

    def get(self, request):
        ex = _exercice(request)
        cf = services.ouvrir_compte_financier(ex) if est_comptable(request.user) else CompteFinancier.objects.filter(exercice=ex).first()
        if cf is None:
            return Response({"exercice": ex.id, "exercice_code": ex.code, "statut": None})
        return Response(CompteFinancierSerializer(cf, context={"request": request}).data)

    def post(self, request):
        ex = _exercice(request)
        code = request.data.get("action")
        cf = services.ouvrir_compte_financier(ex)
        if code == "arreter":
            services.arreter_compte_financier(request.user, ex, request.data.get("observation", ""))
            journaliser(request, "CLOSE", cf, modele="public_accounting.CompteFinancier", changements={"exercice": ex.code})
        elif code == "transmettre":
            services.transmettre_compte_financier(request.user, cf, request.data.get("destinataire", ""), request.data.get("reference", ""), _jour(request.data.get("date")), request.data.get("observation", ""))
            journaliser(request, "OTHER", cf, modele="public_accounting.CompteFinancier", changements={"transmis": request.data.get("destinataire")})
        else:
            raise ValidationError({"action": "Action inconnue (arreter, transmettre)."})
        cf.refresh_from_db()
        return Response(CompteFinancierSerializer(cf, context={"request": request}).data)


class EtatsCompteFinancierView(APIView):
    permission_classes = [LectureComptabilite]

    def get(self, request):
        ex = _exercice(request)
        cf = CompteFinancier.objects.filter(exercice=ex).first()
        figes = bool(cf and cf.snapshot and request.query_params.get("figes", "1") != "0")
        etats = cf.snapshot if figes else services._json_safe(services.etats_compte_financier(ex))
        etats["fige"] = figes
        if request.query_params.get("fmt") == "pdf":
            rep = HttpResponse(exports.compte_financier_pdf(self._reconstituer(etats), ex.code), content_type="application/pdf")
            rep["Content-Disposition"] = f'attachment; filename="compte_financier_{ex.code}.pdf"'
            return rep
        return Response(etats)

    @staticmethod
    def _reconstituer(etats):
        """Le PDF utilise des Decimal : on les restitue à partir du JSON."""
        def conv(o):
            if isinstance(o, dict):
                return {k: conv(v) for k, v in o.items()}
            if isinstance(o, list):
                return [conv(v) for v in o]
            if isinstance(o, str):
                try:
                    return Decimal(o) if o.replace(".", "", 1).replace("-", "", 1).isdigit() and len(o) < 25 else o
                except Exception:
                    return o
            return o
        return conv(etats)


class AnnexeViewSet(viewsets.GenericViewSet):
    queryset = AnnexeCompteFinancier.objects.select_related("compte_financier")
    serializer_class = AnnexeSerializer
    permission_classes = [LectureComptabilite]
    parser_classes = [JSONParser, FormParser, MultiPartParser]

    @action(detail=True, methods=["post"])
    def maj(self, request, pk=None):
        a = self.get_object()
        if a.compte_financier.statut != "EN_PREPARATION":
            raise ValidationError({"detail": "Le compte financier est arrêté : les annexes ne sont plus modifiables."})
        st = request.data.get("statut", a.statut)
        if st not in dict(AnnexeCompteFinancier.STATUT_CHOICES):
            raise ValidationError({"statut": "Statut invalide."})
        f = request.FILES.get("fichier")
        if f is not None:
            if f.size > 15 * 1024 * 1024:
                raise ValidationError({"fichier": "Fichier trop volumineux (15 Mo maximum)."})
            a.fichier = f
            st = "COLLECTEE" if "statut" not in request.data else st
        a.statut, a.commentaire, a.maj_par, a.maj_le = st, request.data.get("commentaire", a.commentaire), request.user, timezone.now()
        a.save()
        return Response(AnnexeSerializer(a, context={"request": request}).data)


class DashboardView(APIView):
    """Espace de l'Agent comptable : indicateurs de travail des cinq services."""

    permission_classes = [LectureComptabilite]

    def get(self, request):
        from expenses.models import DossierDepense
        from revenue.services import relances_a_faire
        from treasury import services as ts

        ex = _exercice(request)
        services.ensure_periodes(ex)
        periodes = ex.periodes_comptables.all()
        cf = CompteFinancier.objects.filter(exercice=ex).first()
        return Response({
            "exercice": {"id": ex.id, "code": ex.code, "statut": ex.statut},
            "depenses": {"a_prendre_en_charge": DossierDepense.objects.filter(statut="TRANSMIS_AC").count(), "a_payer": DossierDepense.objects.filter(statut="PRIS_EN_CHARGE").count(),
                         "rejetes": DossierDepense.objects.filter(statut="REJETE_AC").count()},
            "recouvrement": {"a_prendre_en_charge": TitreRecette.objects.filter(statut="TRANSMIS_AC").count(), "a_encaisser": TitreRecette.objects.filter(statut__in=("PRIS_EN_CHARGE", "ENCAISSE_PARTIEL")).count(),
                             "relances_a_faire": len(relances_a_faire())},
            "comptabilite": {"brouillons": Ecriture.objects.filter(statut="BROUILLON", periode__exercice=ex).count(), "validees": Ecriture.objects.filter(statut="VALIDEE", periode__exercice=ex).count(),
                             "periodes_ouvertes": periodes.filter(statut="OUVERTE").count(), "periodes_total": periodes.count()},
            "tresorerie": {"flux_a_rattacher": len(ts.flux_a_rattacher()), "non_rapproches": MouvementBancaire.objects.filter(rapproche=False).count()},
            "compte_financier": {"statut": cf.statut if cf else "EN_PREPARATION", "annexes_collectees": cf.annexes.filter(statut="COLLECTEE").count() if cf else 0, "annexes_total": cf.annexes.count() if cf else 0},
            "justification_ecarts": sum(1 for j in services.justification() if not j["justifie"]),
        })
