from datetime import date
from decimal import Decimal

from django.db.models import Q
from django.http import HttpResponse
from rest_framework import permissions, status, viewsets
from rest_framework.decorators import action
from rest_framework.exceptions import PermissionDenied, ValidationError
from rest_framework.response import Response
from rest_framework.views import APIView

from budget.permissions import est_agence_comptable, est_responsable
from referentiels.models import ExerciceBudgetaire, Tiers
from referentiels.permissions import est_encadrement_finance, est_membre_finance
from workflow.audit import AuditMixin, journaliser

from . import exports, services
from .models import Avoir, BordereauTitres, Devis, Encaissement, Prestation, Tarif, TitreRecette
from .serializers import (
    AvoirSerializer, BordereauSerializer, DevisDetailSerializer, DevisSerializer, EncaissementSerializer, PrestationSerializer, TarifSerializer,
    TitreDetailSerializer, TitreSerializer,
)


class AccesRecettes(permissions.BasePermission):
    """Pôle financier, ou responsable d'une direction (devis et titres de sa direction)."""

    def has_permission(self, request, view):
        u = request.user
        return bool(u and u.is_authenticated and (est_membre_finance(u) or est_responsable(u)))


class PoleFinancier(permissions.BasePermission):
    def has_permission(self, request, view):
        if request.method in permissions.SAFE_METHODS:
            return est_membre_finance(request.user)
        return est_encadrement_finance(request.user)


class CataloguePermission(permissions.BasePermission):
    """Le catalogue se consulte par tout responsable (il sert à chiffrer les devis) ; il se modifie par le pôle financier."""

    def has_permission(self, request, view):
        u = request.user
        if request.method in permissions.SAFE_METHODS:
            return bool(u and u.is_authenticated and (est_membre_finance(u) or est_responsable(u)))
        return est_encadrement_finance(u)


def _d(v):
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


def _filtrer_direction(qs, user, champ="direction_id"):
    if est_membre_finance(user):
        return qs
    return qs.filter(**{champ: user.profile.direction_id})


class PrestationViewSet(AuditMixin, viewsets.ModelViewSet):
    queryset = Prestation.objects.select_related("direction", "compte")
    serializer_class = PrestationSerializer
    permission_classes = [CataloguePermission]

    def get_queryset(self):
        qs, p = super().get_queryset(), self.request.query_params
        for param, champ in (("direction", "direction_id"), ("categorie", "categorie")):
            if p.get(param):
                qs = qs.filter(**{champ: p[param]})
        if p.get("actif") in ("true", "false"):
            qs = qs.filter(actif=p["actif"] == "true")
        if p.get("search"):
            qs = qs.filter(Q(libelle__icontains=p["search"]) | Q(code__icontains=p["search"]))
        if not est_membre_finance(self.request.user):
            qs = qs.filter(direction_id=self.request.user.profile.direction_id, actif=True)
        return qs

    @action(detail=True, methods=["get", "post"])
    def tarifs(self, request, pk=None):
        presta = self.get_object()
        if request.method == "GET":
            return Response(TarifSerializer(presta.tarifs.select_related("cree_par"), many=True).data)
        if not est_encadrement_finance(request.user):
            raise PermissionDenied("La tarification relève du pôle financier.")
        ser = TarifSerializer(data={**request.data, "prestation": presta.pk})
        ser.is_valid(raise_exception=True)
        if presta.tarifs.filter(date_effet=ser.validated_data["date_effet"]).exists():
            raise ValidationError({"date_effet": "Un tarif existe déjà à cette date."})
        t = ser.save(cree_par=request.user)
        journaliser(request, "CREATE", t, changements={"prestation": presta.code, "montant_ht": str(t.montant_ht), "date_effet": str(t.date_effet)})
        return Response(TarifSerializer(t).data, status=status.HTTP_201_CREATED)


class ClientsView(APIView):
    """Clients de référence proposés dans les devis (lisible par le pôle financier et les responsables de direction)."""

    permission_classes = [AccesRecettes]

    def get(self, request):
        qs = Tiers.objects.filter(actif=True, bloque=False, type_tiers__in=["CLIENT", "FOURNISSEUR_CLIENT", "AUTRE"])
        if request.query_params.get("search"):
            qs = qs.filter(raison_sociale__icontains=request.query_params["search"])
        return Response([{"id": t.id, "code": t.code, "raison_sociale": t.raison_sociale} for t in qs[:300]])


class CalculerView(APIView):
    """Calcul automatique d'un devis (sans l'enregistrer) : tarifs en vigueur, remises, TVA."""

    permission_classes = [AccesRecettes]

    def post(self, request):
        lignes = request.data.get("lignes") or []
        calc, tot = services.calculer(lignes, _jour(request.data.get("date")))
        return Response({"lignes": [{**c, "prestation": c["prestation"].pk if c["prestation"] else None} for c in calc], "totaux": tot})


class DevisViewSet(viewsets.ModelViewSet):
    queryset = Devis.objects.select_related("tiers", "direction", "cree_par", "titre").prefetch_related("lignes")
    permission_classes = [AccesRecettes]

    def get_serializer_class(self):
        return DevisDetailSerializer if self.action == "retrieve" else DevisSerializer

    def get_queryset(self):
        qs, p = _filtrer_direction(super().get_queryset(), self.request.user), self.request.query_params
        for param, champ in (("statut", "statut"), ("exercice", "exercice_id"), ("direction", "direction_id"), ("tiers", "tiers_id")):
            if p.get(param):
                qs = qs.filter(**{champ: p[param]})
        if p.get("search"):
            qs = qs.filter(Q(objet__icontains=p["search"]) | Q(numero__icontains=p["search"]) | Q(tiers__raison_sociale__icontains=p["search"]))
        return qs

    def list(self, request, *args, **kwargs):
        return Response(self.get_serializer(self.filter_queryset(self.get_queryset())[:500], many=True).data)

    def create(self, request, *args, **kwargs):
        ser = self.get_serializer(data=request.data)
        ser.is_valid(raise_exception=True)
        v = ser.validated_data
        d = services.creer_devis(request.user, tiers=v["tiers"], direction=v["direction"], objet=v["objet"], lignes=request.data.get("lignes_saisie") or request.data.get("lignes") or [],
                                 notes=v.get("notes", ""), date_validite=v.get("date_validite"), exercice=v.get("exercice"))
        journaliser(request, "CREATE", d, changements={"montant_ttc": str(d.montant_ttc)})
        return Response(DevisDetailSerializer(d, context=self.get_serializer_context()).data, status=status.HTTP_201_CREATED)

    def partial_update(self, request, *args, **kwargs):
        d = self.get_object()
        if not services.peut_gerer(request.user, d.direction_id):
            raise PermissionDenied("Non autorisé.")
        if d.statut != "BROUILLON":
            raise ValidationError({"detail": "Seul un devis en brouillon est modifiable."})
        for champ in ("objet", "notes", "date_validite"):
            if champ in request.data:
                setattr(d, champ, request.data[champ] or (None if champ == "date_validite" else ""))
        d.save()
        lignes = request.data.get("lignes_saisie") or request.data.get("lignes")
        if lignes is not None:
            services.enregistrer_devis(d, lignes)
        journaliser(request, "UPDATE", d, changements={"montant_ttc": str(d.montant_ttc)})
        return Response(DevisDetailSerializer(d, context=self.get_serializer_context()).data)

    def update(self, request, *args, **kwargs):
        return self.partial_update(request, *args, **kwargs)

    def destroy(self, request, *args, **kwargs):
        d = self.get_object()
        if d.statut != "BROUILLON" or not services.peut_gerer(request.user, d.direction_id):
            raise PermissionDenied("Seul un brouillon peut être supprimé par son équipe.")
        journaliser(request, "DELETE", d, changements={"numero": d.numero})
        d.delete()
        return Response(status=204)

    @action(detail=True, methods=["get"])
    def pdf(self, request, pk=None):
        d = self.get_object()
        rep = HttpResponse(exports.devis_pdf(d), content_type="application/pdf")
        rep["Content-Disposition"] = f'inline; filename="devis-{d.numero or d.pk}.pdf"'
        return rep

    @action(detail=True, methods=["post"])
    def agir(self, request, pk=None):
        d, u, p = self.get_object(), request.user, request.data
        code = p.get("action")
        if code not in {a["code"] for a in services.actions_devis(u, d)}:
            raise PermissionDenied("Action non autorisée dans l'état actuel du devis ou pour votre rôle.")
        if code == "soumettre":
            services.soumettre_devis(d, u, request)
        elif code == "reouvrir":
            services.reouvrir_devis(d)
        elif code == "envoyer":
            services.transition_devis(d, ("VALIDE",), "ENVOYE")
        elif code == "accepter":
            services.transition_devis(d, ("ENVOYE",), "ACCEPTE")
        elif code == "refuser":
            services.transition_devis(d, ("ENVOYE",), "REFUSE")
        elif code == "annuler":
            services.annuler_devis(d, p.get("motif", ""))
        elif code == "emettre":
            t = services.emettre_depuis_devis(d, u)
            journaliser(request, "CREATE", t, modele="revenue.TitreRecette", changements={"depuis_devis": d.numero})
        journaliser(request, "OTHER", d, changements={"action": code})
        d.refresh_from_db()
        return Response(DevisDetailSerializer(d, context=self.get_serializer_context()).data)


class TitreViewSet(viewsets.ModelViewSet):
    queryset = TitreRecette.objects.select_related("tiers", "direction", "prestation", "devis", "facture_labo", "bordereau").prefetch_related("encaissements", "avoirs", "relances")
    permission_classes = [AccesRecettes]
    http_method_names = ["get", "post", "head", "options"]

    def get_serializer_class(self):
        return TitreDetailSerializer if self.action == "retrieve" else TitreSerializer

    def get_queryset(self):
        qs, p = _filtrer_direction(super().get_queryset(), self.request.user), self.request.query_params
        for param, champ in (("statut", "statut"), ("exercice", "exercice_id"), ("direction", "direction_id"), ("tiers", "tiers_id"), ("source", "source")):
            if p.get(param):
                qs = qs.filter(**{champ: p[param]})
        if p.get("search"):
            qs = qs.filter(Q(libelle__icontains=p["search"]) | Q(numero__icontains=p["search"]) | Q(tiers__raison_sociale__icontains=p["search"]))
        return qs

    def list(self, request, *args, **kwargs):
        qs = self.filter_queryset(self.get_queryset())
        if request.query_params.get("a_traiter") == "1":
            ids = [t.id for t in qs if any(a["code"] not in ("annuler", "autoriser_acompte", "demander_avoir") for a in services.actions_titre(request.user, t))]
            qs = qs.filter(id__in=ids)
        if request.query_params.get("echus") == "1":
            qs = qs.filter(id__in=[t.id for t in services.titres_echus(qs=qs)])
        return Response(self.get_serializer(qs[:500], many=True).data)

    def create(self, request, *args, **kwargs):
        p = request.data
        tiers = Tiers.objects.filter(pk=p.get("tiers")).first()
        from core.models import Direction
        direction = Direction.objects.filter(pk=p.get("direction")).first()
        if tiers is None or direction is None:
            raise ValidationError({"detail": "Client et direction (activité) obligatoires."})
        presta = Prestation.objects.filter(pk=p.get("prestation")).first() if p.get("prestation") else None
        t = services.creer_titre_manuel(request.user, tiers=tiers, direction=direction, libelle=p.get("libelle", ""), montant_ht=p.get("montant_ht"), tva_taux=p.get("tva_taux"),
                                        prestation=presta, date_echeance=_jour(p.get("date_echeance")))
        journaliser(request, "CREATE", t, changements={"montant_ttc": str(t.montant_ttc)})
        return Response(TitreDetailSerializer(t, context=self.get_serializer_context()).data, status=status.HTTP_201_CREATED)

    @action(detail=True, methods=["post"])
    def agir(self, request, pk=None):
        t, u, p = self.get_object(), request.user, request.data
        code = p.get("action")
        if code not in {a["code"] for a in services.actions_titre(u, t)}:
            raise PermissionDenied("Action non autorisée dans l'état actuel du titre ou pour votre rôle.")
        if code == "soumettre":
            services.soumettre_titre(t, u, request)
        elif code == "reouvrir":
            services.reouvrir_titre(t)
        elif code == "transmettre":
            services.transmettre([t], u, p.get("observation", ""))
        elif code == "prendre_en_charge":
            services.prendre_en_charge(t, u)
        elif code == "rejeter_ac":
            services.rejeter_ac(t, u, p.get("motif", ""))
        elif code == "reprendre":
            services.reprendre(t)
        elif code == "encaisser":
            services.encaisser(t, u, _d(p.get("montant")), _jour(p.get("date")), p.get("mode", "VIREMENT"), p.get("reference", ""))
        elif code == "autoriser_acompte":
            services.autoriser_acompte(t, not t.acompte_autorise)
        elif code == "demander_avoir":
            services.demander_avoir(t, u, _d(p.get("montant")), p.get("motif", ""), request)
        elif code == "relancer":
            services.enregistrer_relance(t, u, int(p.get("niveau") or 1), p.get("canal", "EMAIL"), p.get("message", ""))
        elif code == "annuler":
            services.annuler_titre(t, u, p.get("motif", ""))
        journaliser(request, "OTHER", t, changements={"action": code})
        t.refresh_from_db()
        return Response(TitreDetailSerializer(t, context=self.get_serializer_context()).data)

    @action(detail=False, methods=["post"])
    def transmettre(self, request):
        if not est_encadrement_finance(request.user):
            raise PermissionDenied("La transmission à l'Agence comptable relève du pôle financier.")
        ids = request.data.get("titres") or []
        titres = list(TitreRecette.objects.filter(pk__in=ids))
        if len(titres) != len(set(ids)):
            raise ValidationError({"detail": "Titre introuvable."})
        b = services.transmettre(titres, request.user, request.data.get("observation", ""))
        journaliser(request, "OTHER", b, modele="revenue.BordereauTitres", changements={"titres": ids})
        return Response(BordereauSerializer(b).data, status=status.HTTP_201_CREATED)

    @action(detail=False, methods=["get"])
    def export(self, request):
        if not est_membre_finance(request.user):
            raise PermissionDenied("Réservé au pôle financier.")
        rep = HttpResponse(exports.titres_xlsx(self.filter_queryset(self.get_queryset())), content_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")
        rep["Content-Disposition"] = 'attachment; filename="titres_de_recettes.xlsx"'
        journaliser(request, "OTHER", modele="revenue.TitreRecette", objet_repr="Export des titres de recettes")
        return rep


class EncaissementViewSet(viewsets.ReadOnlyModelViewSet):
    queryset = Encaissement.objects.select_related("titre", "titre__tiers", "saisi_par")
    serializer_class = EncaissementSerializer
    permission_classes = [PoleFinancier]

    def get_queryset(self):
        qs, p = super().get_queryset(), self.request.query_params
        if p.get("exercice"):
            qs = qs.filter(titre__exercice_id=p["exercice"])
        if p.get("titre"):
            qs = qs.filter(titre_id=p["titre"])
        return qs

    @action(detail=True, methods=["get"])
    def recu(self, request, pk=None):
        e = self.get_object()
        rep = HttpResponse(exports.recu_pdf(e), content_type="application/pdf")
        rep["Content-Disposition"] = f'inline; filename="{e.numero_recu}.pdf"'
        return rep


class AvoirViewSet(viewsets.ReadOnlyModelViewSet):
    queryset = Avoir.objects.select_related("titre", "demandeur")
    serializer_class = AvoirSerializer
    permission_classes = [PoleFinancier]


class BordereauViewSet(viewsets.ReadOnlyModelViewSet):
    queryset = BordereauTitres.objects.select_related("transmis_par").prefetch_related("titres")
    serializer_class = BordereauSerializer
    permission_classes = [PoleFinancier]


class CreancesView(APIView):
    permission_classes = [PoleFinancier]

    def get(self, request):
        data = services.creances()
        if request.query_params.get("fmt") == "xlsx":
            titres = sorted(services.titres_echus(), key=lambda t: t.date_echeance)
            rep = HttpResponse(exports.creances_xlsx(titres), content_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")
            rep["Content-Disposition"] = 'attachment; filename="creances.xlsx"'
            return rep
        echus = sorted(services.titres_echus(), key=lambda t: t.date_echeance)
        data["titres_echus"] = TitreSerializer(echus[:100], many=True, context={"request": request}).data
        return Response(data)


class RelancesView(APIView):
    """Relances suggérées selon l'ancienneté des impayés (aucun message n'est envoyé automatiquement)."""

    permission_classes = [PoleFinancier]

    def get(self, request):
        return Response([{"titre": TitreSerializer(r["titre"], context={"request": request}).data, "niveau": r["niveau"], "jours_retard": r["jours_retard"], "message": r["message"]}
                         for r in services.relances_a_faire()])


class StatistiquesView(APIView):
    permission_classes = [PoleFinancier]

    def get(self, request):
        eid = request.query_params.get("exercice")
        ex = ExerciceBudgetaire.objects.filter(pk=eid).first() if eid else (ExerciceBudgetaire.objects.filter(est_courant=True).first())
        return Response({"exercice": ex.id if ex else None, **services.statistiques(ex)})


class DashboardView(APIView):
    permission_classes = [PoleFinancier]

    def get(self, request):
        eid = request.query_params.get("exercice")
        ex = ExerciceBudgetaire.objects.filter(pk=eid).first() if eid else (ExerciceBudgetaire.objects.filter(est_courant=True).first())
        titres = TitreRecette.objects.filter(exercice=ex) if ex else TitreRecette.objects.none()
        cre = services.creances()
        return Response({
            "statistiques": services.statistiques(ex), "creances": cre,
            "a_transmettre": titres.filter(statut="EMIS").count(), "chez_ac": titres.filter(statut__in=("TRANSMIS_AC", "PRIS_EN_CHARGE")).count(),
            "rejets_ac": titres.filter(statut="REJETE_AC").count(), "relances_a_faire": len(services.relances_a_faire()),
            "devis_en_cours": Devis.objects.filter(exercice=ex, statut__in=("EN_VALIDATION", "VALIDE", "ENVOYE", "ACCEPTE")).count() if ex else 0,
            "devis_a_facturer": Devis.objects.filter(exercice=ex, statut="ACCEPTE").count() if ex else 0,
        })
