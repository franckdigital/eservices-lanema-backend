import io

from django.db.models import Q
from django.http import HttpResponse
from rest_framework import permissions, status, viewsets
from rest_framework.decorators import action
from rest_framework.exceptions import PermissionDenied, ValidationError
from rest_framework.response import Response
from rest_framework.views import APIView

from budget.permissions import est_responsable
from referentiels.models import ExerciceBudgetaire, Tiers
from referentiels.permissions import est_membre_finance
from workflow.audit import AuditMixin, journaliser

from . import services
from .models import Avenant, BesoinAnnuel, Commande, Garantie, LignePlan, Marche, Offre, Penalite, PieceMarche
from .permissions import BesoinPermission, MarchesLecture
from .serializers import (
    BesoinSerializer, EvaluationSerializer, FournisseurSerializer, GarantieSerializer, LignePlanSerializer, MarcheDetailSerializer, MarcheSerializer,
    OffreSerializer, PieceSerializer,
)


def exercice_demande(request):
    eid = request.query_params.get("exercice")
    qs = ExerciceBudgetaire.objects.all()
    return qs.filter(pk=eid).first() if eid else (qs.filter(est_courant=True).first() or qs.first())


class BesoinViewSet(AuditMixin, viewsets.ModelViewSet):
    queryset = BesoinAnnuel.objects.select_related("direction", "cree_par")
    serializer_class = BesoinSerializer
    permission_classes = [BesoinPermission]

    def get_queryset(self):
        qs, u, p = super().get_queryset(), self.request.user, self.request.query_params
        if not est_membre_finance(u):
            qs = qs.filter(direction_id=u.profile.direction_id)
        for k, c in (("exercice", "exercice_id"), ("statut", "statut"), ("direction", "direction_id")):
            if p.get(k):
                qs = qs.filter(**{c: p[k]})
        return qs

    def create(self, request, *args, **kwargs):
        ser = self.get_serializer(data=request.data)
        ser.is_valid(raise_exception=True)
        d = ser.validated_data.get("direction")
        if d and not est_membre_finance(request.user) and d.pk != request.user.profile.direction_id:
            raise PermissionDenied("Vous ne pouvez exprimer que les besoins de votre propre direction.")
        b = services.creer_besoin(request.user, **ser.validated_data)
        journaliser(request, "CREATE", b, changements={"montant": str(b.montant_estime)})
        return Response(self.get_serializer(b).data, status=status.HTTP_201_CREATED)

    def _modifiable(self, b):
        u = self.request.user
        if b.statut != "SOUMIS":
            raise ValidationError({"detail": "Un besoin déjà traité ne peut plus être modifié."})
        if not (est_membre_finance(u) or (est_responsable(u) and b.direction_id == u.profile.direction_id)):
            raise PermissionDenied("Non autorisé.")

    def partial_update(self, request, *args, **kwargs):
        self._modifiable(self.get_object())
        return super().partial_update(request, *args, **kwargs)

    def destroy(self, request, *args, **kwargs):
        self._modifiable(self.get_object())
        return super().destroy(request, *args, **kwargs)

    @action(detail=True, methods=["post"])
    def decider(self, request, pk=None):
        from referentiels.permissions import est_encadrement_finance

        if not est_encadrement_finance(request.user):
            raise PermissionDenied("Réservé au pôle financier.")
        b = services.decider_besoin(self.get_object(), request.user, request.data.get("decision"), request.data.get("motif", ""))
        journaliser(request, "UPDATE", b, changements={"decision": b.statut})
        return Response(self.get_serializer(b).data)

    @action(detail=True, methods=["post"], url_path="integrer-au-plan")
    def integrer(self, request, pk=None):
        from referentiels.permissions import est_encadrement_finance

        if not est_encadrement_finance(request.user):
            raise PermissionDenied("Réservé au pôle financier.")
        champs = {k: request.data.get(k) for k in ("procedure", "date_lancement_prevue", "date_attribution_prevue", "date_fin_prevue", "ligne_budgetaire_id") if request.data.get(k)}
        ligne = services.integrer_au_plan(self.get_object(), request.user, **champs)
        journaliser(request, "CREATE", ligne)
        return Response(LignePlanSerializer(ligne).data, status=201)


class LignePlanViewSet(AuditMixin, viewsets.ModelViewSet):
    queryset = LignePlan.objects.select_related("direction", "ligne_budgetaire")
    serializer_class = LignePlanSerializer
    permission_classes = [MarchesLecture]

    def get_queryset(self):
        qs, p = super().get_queryset(), self.request.query_params
        for k, c in (("exercice", "exercice_id"), ("statut", "statut"), ("direction", "direction_id")):
            if p.get(k):
                qs = qs.filter(**{c: p[k]})
        return qs

    def perform_create(self, serializer):
        ex = serializer.validated_data.get("exercice")
        services.verifier_exercice_ouvert_date(ex)
        serializer.save(cree_par=self.request.user)

    @action(detail=True, methods=["post"], url_path="creer-marche")
    def creer_marche(self, request, pk=None):
        m = services.creer_marche(request.user, ligne=self.get_object())
        journaliser(request, "CREATE", m)
        return Response(MarcheDetailSerializer(m, context={"request": request}).data, status=201)

    @action(detail=True, methods=["post"])
    def abandonner(self, request, pk=None):
        l = self.get_object()
        if l.statut != "PLANIFIE":
            raise ValidationError({"detail": "Seule une ligne planifiée peut être abandonnée."})
        l.statut = "ABANDONNE"
        l.save(update_fields=["statut"])
        return Response(self.get_serializer(l).data)


class MarcheViewSet(AuditMixin, viewsets.ModelViewSet):
    queryset = Marche.objects.select_related("direction", "attributaire", "ligne_budgetaire")
    serializer_class = MarcheSerializer
    permission_classes = [MarchesLecture]
    http_method_names = ["get", "post", "patch", "head", "options"]

    def get_serializer_class(self):
        return MarcheDetailSerializer if self.action == "retrieve" else MarcheSerializer

    def get_queryset(self):
        qs, p = super().get_queryset(), self.request.query_params
        for k, c in (("exercice", "exercice_id"), ("statut", "statut"), ("direction", "direction_id"), ("procedure", "procedure"), ("attributaire", "attributaire_id")):
            if p.get(k):
                qs = qs.filter(**{c: p[k]})
        if p.get("search"):
            qs = qs.filter(Q(objet__icontains=p["search"]) | Q(numero__icontains=p["search"]))
        return qs

    def create(self, request, *args, **kwargs):
        ser = MarcheSerializer(data=request.data, context={"request": request})
        ser.is_valid(raise_exception=True)
        champs = dict(ser.validated_data)
        ligne = champs.pop("ligne_plan", None)
        m = services.creer_marche(request.user, ligne=ligne, **champs)
        journaliser(request, "CREATE", m, changements={"estime": str(m.montant_estime)})
        return Response(MarcheDetailSerializer(m, context={"request": request}).data, status=201)

    def partial_update(self, request, *args, **kwargs):
        m = self.get_object()
        if m.statut != "PREPARATION":
            raise ValidationError({"detail": "Un marché lancé n'est plus modifiable."})
        ser = MarcheSerializer(m, data=request.data, partial=True, context={"request": request})
        ser.is_valid(raise_exception=True)
        for c in ("exercice", "direction", "ligne_plan"):
            ser.validated_data.pop(c, None)
        ser.save()
        return Response(MarcheDetailSerializer(m, context={"request": request}).data)

    @action(detail=True, methods=["post"])
    def agir(self, request, pk=None):
        m, u, d = self.get_object(), request.user, request.data
        a = d.get("action")
        if a not in services.actions_possibles(u, m) and a not in ("decider_avenant", "decider_penalite", "liberer_garantie"):
            raise ValidationError({"detail": f"Action « {a} » impossible à ce stade du marché."})
        sortie = None
        if a == "lancer":
            services.lancer(m, u, d.get("date_limite_offres"), d.get("reference_appel", ""), d.get("date_lancement"))
        elif a == "offre":
            t = Tiers.objects.filter(pk=d.get("soumissionnaire")).first()
            if t is None:
                raise ValidationError({"soumissionnaire": "Fournisseur introuvable."})
            sortie = OffreSerializer(services.enregistrer_offre(m, u, t, d.get("montant"), d.get("date_reception"), d.get("delai_jours") or None, d.get("observation", ""))).data
        elif a == "cloturer_offres":
            services.cloturer_offres(m, u)
        elif a == "evaluer":
            services.evaluer(m, u, d.get("notes") or [])
        elif a == "proposer":
            o = Offre.objects.filter(pk=d.get("offre")).first()
            if o is None:
                raise ValidationError({"offre": "Offre introuvable."})
            services.proposer_attribution(m, u, o, request)
        elif a in ("infructueux", "annuler"):
            services.clore_sans_suite(m, u, "INFRUCTUEUX" if a == "infructueux" else "ANNULE", d.get("motif", ""))
        elif a == "contractualiser":
            services.contractualiser(m, u, d.get("date_signature"), d.get("delai_execution_jours") or None, d.get("taux_penalite_jour") or None,
                                     d.get("plafond_penalite_pct") or None, d.get("taux_retenue_garantie") or None)
        elif a == "demarrer":
            services.demarrer_execution(m, u, d.get("date_demarrage"))
        elif a == "commande":
            services.passer_commande(m.contrat, u, d.get("reference"), d.get("objet", m.objet), d.get("montant") or 0, d.get("date_commande"), d.get("date_livraison_prevue") or None)
        elif a == "livraison":
            cmd = Commande.objects.filter(pk=d.get("commande"), contrat__marche=m).first()
            if cmd is None:
                raise ValidationError({"commande": "Commande introuvable."})
            services.enregistrer_livraison(cmd, u, d.get("montant") or 0, d.get("date_livraison"), d.get("bon_livraison", ""), d.get("conforme", True), d.get("observation", ""))
        elif a == "reception":
            services.enregistrer_reception(m.contrat, u, d.get("type_reception"), d.get("date_reception"), d.get("reserves", ""), d.get("conforme", True), d.get("pv_numero", ""))
        elif a == "avenant":
            services.proposer_avenant(m.contrat, u, d.get("objet", ""), d.get("variation_montant") or 0, d.get("variation_delai_jours") or 0, d.get("date_avenant"))
        elif a == "decider_avenant":
            av = Avenant.objects.filter(pk=d.get("avenant"), contrat__marche=m).first()
            if av is None:
                raise ValidationError({"avenant": "Avenant introuvable."})
            services.decider_avenant(av, u, d.get("decision"), d.get("motif", ""))
        elif a == "garantie":
            ser = GarantieSerializer(data={**{k: v for k, v in d.items() if k != "action"}, "contrat": m.contrat.pk})
            ser.is_valid(raise_exception=True)
            ser.save()
            services.hist(m, "GARANTIE", f"{ser.instance.get_type_garantie_display()} enregistrée", u)
        elif a == "liberer_garantie":
            g = Garantie.objects.filter(pk=d.get("garantie"), contrat__marche=m).first()
            if g is None:
                raise ValidationError({"garantie": "Garantie introuvable."})
            services.liberer_garantie(g, u, d.get("date"))
        elif a == "penalite":
            services.calculer_penalite_retard(m.contrat, u)
        elif a == "decider_penalite":
            p = Penalite.objects.filter(pk=d.get("penalite"), contrat__marche=m).first()
            if p is None:
                raise ValidationError({"penalite": "Pénalité introuvable."})
            services.decider_penalite(p, u, d.get("decision"))
        elif a == "cloturer":
            services.cloturer_marche(m, u)
        else:
            raise ValidationError({"detail": "Action inconnue."})
        journaliser(request, "UPDATE", m, changements={"action": a})
        m.refresh_from_db()
        data = MarcheDetailSerializer(m, context={"request": request}).data
        if sortie is not None:
            data["resultat"] = sortie
        return Response(data)

    @action(detail=True, methods=["post"], url_path="pieces")
    def ajouter_piece(self, request, pk=None):
        m = self.get_object()
        f = request.FILES.get("fichier")
        if f is None:
            raise ValidationError({"fichier": "Joignez un fichier."})
        if f.size > 15 * 1024 * 1024:
            raise ValidationError({"fichier": "Fichier trop volumineux (15 Mo maximum)."})
        p = PieceMarche.objects.create(marche=m, fichier=f, type_piece=request.data.get("type_piece", "AUTRE"), libelle=request.data.get("libelle") or f.name[:200], ajoute_par=request.user)
        services.hist(m, "PIECE", f"Pièce ajoutée : {p.libelle}", request.user)
        return Response(PieceSerializer(p, context={"request": request}).data, status=201)


class FournisseurViewSet(viewsets.ReadOnlyModelViewSet):
    """Répertoire des fournisseurs : Tiers fournisseurs avec qualification, évaluations et historique des marchés."""

    queryset = Tiers.objects.filter(type_tiers__in=("FOURNISSEUR", "FOURNISSEUR_CLIENT")).select_related("qualification")
    serializer_class = FournisseurSerializer
    permission_classes = [MarchesLecture]

    def get_queryset(self):
        qs, p = super().get_queryset(), self.request.query_params
        if p.get("search"):
            qs = qs.filter(Q(raison_sociale__icontains=p["search"]) | Q(code__icontains=p["search"]) | Q(ncc__icontains=p["search"]))
        if p.get("statut"):
            qs = qs.filter(qualification__statut=p["statut"]) if p["statut"] != "EN_ATTENTE" else qs.filter(Q(qualification__isnull=True) | Q(qualification__statut="EN_ATTENTE"))
        return qs

    @action(detail=True, methods=["post"])
    def qualifier(self, request, pk=None):
        d = request.data
        champs = {k: d.get(k) for k in ("categories", "date_agrement", "regularite_fiscale_jusqu", "regularite_sociale_jusqu", "registre_commerce_jusqu") if k in d}
        services.qualifier_fournisseur(self.get_object(), request.user, d.get("statut"), d.get("motif", ""), **champs)
        journaliser(request, "UPDATE", self.get_object(), changements={"qualification": d.get("statut")})
        return Response(self.get_serializer(Tiers.objects.get(pk=pk)).data)

    @action(detail=True, methods=["get", "post"])
    def evaluations(self, request, pk=None):
        t = self.get_object()
        if request.method == "POST":
            d = request.data
            marche = Marche.objects.filter(pk=d.get("marche")).first() if d.get("marche") else None
            ev = services.evaluer_fournisseur(t, request.user, d.get("note", 0), marche, d.get("delais") or None, d.get("qualite") or None, d.get("commentaire", ""), d.get("date"))
            return Response(EvaluationSerializer(ev).data, status=201)
        return Response(EvaluationSerializer(t.evaluations.select_related("marche", "evalue_par"), many=True).data)

    @action(detail=True, methods=["get"])
    def marches(self, request, pk=None):
        t = self.get_object()
        rows = services.tableau_suivi(attributaire_id=t.pk)
        return Response(rows)


class GarantieViewSet(viewsets.ModelViewSet):
    queryset = Garantie.objects.select_related("contrat", "contrat__fournisseur")
    serializer_class = GarantieSerializer
    permission_classes = [MarchesLecture]
    http_method_names = ["get", "head", "options"]

    def get_queryset(self):
        qs, p = super().get_queryset(), self.request.query_params
        if p.get("statut") == "ECHUE":
            from django.utils import timezone

            qs = qs.filter(statut="ACTIVE", date_echeance__lt=timezone.localdate())
        elif p.get("statut"):
            qs = qs.filter(statut=p["statut"])
        if p.get("exercice"):
            qs = qs.filter(contrat__marche__exercice_id=p["exercice"])
        return qs


class DashboardView(APIView):
    permission_classes = [MarchesLecture]

    def get(self, request):
        ex = exercice_demande(request)
        if ex is None:
            return Response({"detail": "Aucun exercice."}, status=404)
        return Response(services.dashboard(ex))


class AlertesView(APIView):
    permission_classes = [MarchesLecture]

    def get(self, request):
        return Response(services.alertes(exercice_demande(request)))


class SuiviView(APIView):
    """Tableau de suivi des marchés (JSON ou Excel avec ?fmt=xlsx)."""

    permission_classes = [MarchesLecture]

    def get(self, request):
        ex = exercice_demande(request)
        rows = services.tableau_suivi(ex, statut=request.query_params.get("statut"))
        if request.query_params.get("fmt") == "xlsx":
            from . import exports

            r = HttpResponse(exports.suivi_xlsx(ex, rows), content_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")
            r["Content-Disposition"] = f'attachment; filename="suivi-marches-{ex.code}.xlsx"'
            return r
        return Response(rows)


class ParametresView(APIView):
    """Seuils et pondérations indicatifs (à confirmer avec la DAAF)."""

    permission_classes = [MarchesLecture]

    def get(self, request):
        from referentiels.services import get_parametre

        cles = ("marche_seuil_cotation", "marche_seuil_consultation", "marche_offres_minimum", "marche_ponderation_technique", "marche_plafond_avenants_pct", "marche_alerte_jours")
        return Response({c: get_parametre(c) for c in cles})
