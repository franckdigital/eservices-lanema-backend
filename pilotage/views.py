from datetime import date

from rest_framework import permissions, serializers, viewsets
from rest_framework.decorators import action
from rest_framework.exceptions import PermissionDenied, ValidationError
from rest_framework.response import Response
from rest_framework.views import APIView

from budget.permissions import est_responsable
from core.direction_access import is_full_access_user, user_direction_code
from core.models import Direction
from referentiels.permissions import est_admin_daaf, est_encadrement_finance, est_membre_finance
from treasury.permissions import est_comptable
from workflow.audit import AuditMixin, journaliser

from . import exports, services
from .models import Audit, ExecutionControle, PointControle, RapportPeriodique, Recommandation, SuiviRecommandation


def acces_complet(u):
    return bool(u and u.is_authenticated and (u.is_superuser or is_full_access_user(u)))


def droits(u):
    p = getattr(u, "profile", None)
    return {
        "dg": acces_complet(u) or est_admin_daaf(u),
        "daaf": acces_complet(u) or est_encadrement_finance(u),
        "ac": acces_complet(u) or est_admin_daaf(u) or est_comptable(u) or user_direction_code(u) == "AC",
        "finance": est_membre_finance(u),
        "ecriture": acces_complet(u) or est_encadrement_finance(u),
        "direction": p.direction_id if p else None,
        "responsable": est_responsable(u),
    }


def _date(v, defaut=None):
    return date.fromisoformat(v) if v else defaut


class Connecte(permissions.BasePermission):
    def has_permission(self, request, view):
        return bool(request.user and request.user.is_authenticated)


class FinanceLecture(permissions.BasePermission):
    def has_permission(self, request, view):
        u = request.user
        if request.method in permissions.SAFE_METHODS:
            return est_membre_finance(u)
        return acces_complet(u) or est_encadrement_finance(u)


def nom(u):
    return (u.get_full_name() or u.username) if u else None


# ---------------------------------------------------------------- Tableaux de bord
class DroitsView(APIView):
    permission_classes = [Connecte]

    def get(self, request):
        return Response(droits(request.user))


class TableauView(APIView):
    permission_classes = [Connecte]

    def get(self, request, tableau):
        d, jour = droits(request.user), _date(request.query_params.get("au"))
        if tableau == "dg":
            if not d["dg"]:
                raise PermissionDenied("Réservé à la Direction générale et à la DAAF.")
            return Response(services.tableau_dg(jour))
        if tableau == "daaf":
            if not d["daaf"]:
                raise PermissionDenied("Réservé à la DAAF et au Service financier.")
            return Response(services.tableau_daaf(jour))
        if tableau == "ac":
            if not d["ac"]:
                raise PermissionDenied("Réservé à l'Agence comptable.")
            return Response(services.tableau_ac(jour))
        if tableau == "direction":
            did = request.query_params.get("direction") or d["direction"]
            if not (d["finance"] or d["dg"]) and str(did) != str(d["direction"]):
                raise PermissionDenied("Vous ne pouvez consulter que le tableau de bord de votre direction.")
            if not (d["finance"] or d["dg"] or d["responsable"]):
                raise PermissionDenied("Réservé aux responsables de direction.")
            direction = Direction.objects.filter(pk=did).first()
            if direction is None:
                raise ValidationError({"direction": "Direction introuvable."})
            return Response(services.tableau_direction(direction, jour))
        raise ValidationError({"detail": "Tableau inconnu."})


class IndicateursView(APIView):
    permission_classes = [FinanceLecture]

    def get(self, request):
        du, au = services.periode_exercice(_date(request.query_params.get("au")))
        du = _date(request.query_params.get("du"), du)
        s = services.synthese(du, au)
        return Response({"du": du, "au": au, "synthese": s, "indicateurs": services.indicateurs(du, au, s)})


class TendancesView(APIView):
    permission_classes = [FinanceLecture]

    def get(self, request):
        n = min(max(int(request.query_params.get("mois", 12)), 3), 36)
        d = Direction.objects.filter(pk=request.query_params.get("direction")).first() if request.query_params.get("direction") else None
        return Response(services.tendances(n, _date(request.query_params.get("au")), d))


class AlertesView(APIView):
    permission_classes = [FinanceLecture]

    def get(self, request):
        return Response(services.alertes_consolidees(_date(request.query_params.get("au"))))


class AnomaliesView(APIView):
    """GET : anomalies détectées (?toutes=1 pour inclure les anomalies traitées). POST : décision sur une anomalie."""

    permission_classes = [FinanceLecture]

    def get(self, request):
        return Response({"regles": services.REGLES, "anomalies": services.anomalies(request.query_params.get("toutes") == "1")})

    def post(self, request):
        t = services.traiter_anomalie(request.user, request.data.get("cle", ""), request.data.get("decision"), request.data.get("commentaire", ""))
        journaliser(request, "VALIDATE", modele="pilotage.Anomalie", objet_id=t.cle[:100], objet_repr=t.cle, changements={"decision": t.decision})
        return Response({"cle": t.cle, "decision": t.decision})


# ---------------------------------------------------------------- Audits et recommandations
class SuiviSerializer(serializers.ModelSerializer):
    par_nom = serializers.SerializerMethodField()

    class Meta:
        model = SuiviRecommandation
        fields = ["id", "date", "avancement", "commentaire", "preuve", "par_nom"]

    def get_par_nom(self, o):
        return nom(o.par)


class RecommandationSerializer(serializers.ModelSerializer):
    statut_libelle = serializers.CharField(source="get_statut_display", read_only=True)
    criticite_libelle = serializers.CharField(source="get_criticite_display", read_only=True)
    direction_nom = serializers.CharField(source="direction.nom", read_only=True, default=None)
    responsable_nom = serializers.SerializerMethodField()
    audit_reference = serializers.CharField(source="audit.reference", read_only=True, default=None)
    suivis = SuiviSerializer(many=True, read_only=True)
    echue = serializers.SerializerMethodField()

    class Meta:
        model = Recommandation
        fields = ["id", "audit", "audit_reference", "numero", "libelle", "processus", "criticite", "criticite_libelle", "direction", "direction_nom", "responsable", "responsable_nom", "echeance",
                  "statut", "statut_libelle", "avancement", "motif_non_retenue", "verifiee_le", "suivis", "echue"]
        read_only_fields = ["id", "numero", "statut", "avancement", "motif_non_retenue", "verifiee_le"]

    def get_responsable_nom(self, o):
        return nom(o.responsable)

    def get_echue(self, o):
        from django.utils import timezone

        return bool(o.echeance and o.echeance < timezone.localdate() and o.statut in ("OUVERTE", "EN_COURS"))


class AuditSerializer(serializers.ModelSerializer):
    type_libelle = serializers.CharField(source="get_type_audit_display", read_only=True)
    statut_libelle = serializers.CharField(source="get_statut_display", read_only=True)
    direction_nom = serializers.CharField(source="direction.nom", read_only=True, default=None)
    nb_recommandations = serializers.IntegerField(source="recommandations.count", read_only=True)
    closes = serializers.SerializerMethodField()

    class Meta:
        model = Audit
        fields = ["id", "reference", "titre", "type_audit", "type_libelle", "auditeur", "perimetre", "direction", "direction_nom", "date_debut", "date_fin", "statut", "statut_libelle", "synthese",
                  "rapport", "nb_recommandations", "closes"]
        read_only_fields = ["id", "reference", "rapport"]

    def get_closes(self, o):
        return o.recommandations.filter(statut="CLOSE").count()


class AuditViewSet(AuditMixin, viewsets.ModelViewSet):
    queryset = Audit.objects.select_related("direction")
    serializer_class = AuditSerializer
    permission_classes = [FinanceLecture]
    http_method_names = ["get", "post", "patch", "head", "options"]

    def create(self, request, *args, **kwargs):
        ser = self.get_serializer(data=request.data)
        ser.is_valid(raise_exception=True)
        a = services.creer_audit(request.user, **ser.validated_data)
        journaliser(request, "CREATE", a)
        return Response(self.get_serializer(a).data, status=201)

    @action(detail=True, methods=["post"])
    def rapport(self, request, pk=None):
        a = self.get_object()
        f = request.FILES.get("fichier")
        if f is None or f.size > 30 * 1024 * 1024:
            raise ValidationError({"fichier": "Joignez le rapport (30 Mo maximum)."})
        a.rapport = f
        a.save(update_fields=["rapport"])
        return Response(self.get_serializer(a).data)


class RecommandationPermission(permissions.BasePermission):
    """Pôle financier : tout ; responsable désigné ou responsable de la direction concernée : lecture et suivi de ses recommandations."""

    def has_permission(self, request, view):
        u = request.user
        if not (u and u.is_authenticated):
            return False
        if request.method in permissions.SAFE_METHODS or getattr(view, "action", None) == "suivre":
            return True
        return acces_complet(u) or est_encadrement_finance(u)


class RecommandationViewSet(AuditMixin, viewsets.ModelViewSet):
    queryset = Recommandation.objects.select_related("audit", "direction", "responsable").prefetch_related("suivis__par")
    serializer_class = RecommandationSerializer
    permission_classes = [RecommandationPermission]
    http_method_names = ["get", "post", "patch", "head", "options"]

    def get_queryset(self):
        qs, u, p = super().get_queryset(), self.request.user, self.request.query_params
        if not (est_membre_finance(u) or acces_complet(u)):
            prof = getattr(u, "profile", None)
            from django.db.models import Q

            qs = qs.filter(Q(responsable=u) | Q(direction_id=prof.direction_id if prof and est_responsable(u) else -1))
        for k, c in (("statut", "statut"), ("audit", "audit_id"), ("criticite", "criticite"), ("direction", "direction_id")):
            if p.get(k):
                qs = qs.filter(**{c: p[k]})
        if p.get("echues") == "1":
            from django.utils import timezone

            qs = qs.filter(statut__in=("OUVERTE", "EN_COURS"), echeance__lt=timezone.localdate())
        return qs

    def create(self, request, *args, **kwargs):
        ser = self.get_serializer(data=request.data)
        ser.is_valid(raise_exception=True)
        v = dict(ser.validated_data)
        r = services.creer_recommandation(request.user, v.pop("audit", None), **v)
        journaliser(request, "CREATE", r)
        return Response(self.get_serializer(r).data, status=201)

    @action(detail=True, methods=["post"])
    def suivre(self, request, pk=None):
        r = self.get_object()
        u = request.user
        if not (est_encadrement_finance(u) or acces_complet(u) or r.responsable_id == u.pk):
            raise PermissionDenied("Seul le responsable de la recommandation ou le pôle financier en renseigne le suivi.")
        r = services.suivre(r, u, request.data.get("avancement", 0), request.data.get("commentaire", ""), request.FILES.get("preuve"))
        journaliser(request, "UPDATE", r, changements={"avancement": r.avancement})
        return Response(self.get_serializer(r).data)

    @action(detail=True, methods=["post"])
    def verifier(self, request, pk=None):
        r = services.verifier(self.get_object(), request.user, str(request.data.get("conforme", "true")).lower() in ("1", "true"), request.data.get("commentaire", ""))
        journaliser(request, "VALIDATE", r, changements={"statut": r.statut})
        return Response(self.get_serializer(r).data)

    @action(detail=True, methods=["post"], url_path="non-retenue")
    def non_retenue(self, request, pk=None):
        r = services.ne_pas_retenir(self.get_object(), request.user, request.data.get("motif", ""))
        journaliser(request, "UPDATE", r, changements={"statut": r.statut})
        return Response(self.get_serializer(r).data)


# ---------------------------------------------------------------- Contrôle interne
class ExecutionSerializer(serializers.ModelSerializer):
    resultat_libelle = serializers.CharField(source="get_resultat_display", read_only=True)
    par_nom = serializers.SerializerMethodField()
    recommandation_numero = serializers.CharField(source="recommandation.numero", read_only=True, default=None)

    class Meta:
        model = ExecutionControle
        fields = ["id", "point", "date_controle", "periode", "resultat", "resultat_libelle", "constat", "preuve", "recommandation", "recommandation_numero", "par_nom"]

    def get_par_nom(self, o):
        return nom(o.par)


class PointSerializer(serializers.ModelSerializer):
    processus_libelle = serializers.CharField(source="get_processus_display", read_only=True)
    frequence_libelle = serializers.CharField(source="get_frequence_display", read_only=True)
    derniere = serializers.SerializerMethodField()
    automatique = serializers.SerializerMethodField()

    class Meta:
        model = PointControle
        fields = ["id", "code", "libelle", "processus", "processus_libelle", "objectif", "frequence", "frequence_libelle", "direction", "regle_anomalie", "actif", "derniere", "automatique"]

    def get_derniere(self, o):
        e = o.executions.first()
        return ExecutionSerializer(e).data if e else None

    def get_automatique(self, o):
        return o.regle_anomalie in services.REGLES


class PointViewSet(AuditMixin, viewsets.ModelViewSet):
    queryset = PointControle.objects.prefetch_related("executions")
    serializer_class = PointSerializer
    permission_classes = [FinanceLecture]

    @action(detail=True, methods=["get", "post"])
    def executions(self, request, pk=None):
        p = self.get_object()
        if request.method == "GET":
            return Response(ExecutionSerializer(p.executions.select_related("par", "recommandation"), many=True).data)
        if not (acces_complet(request.user) or est_encadrement_finance(request.user)):
            raise PermissionDenied()
        from django.contrib.auth.models import User

        e = services.executer_controle(request.user, p, request.data.get("resultat"), request.data.get("periode", ""), request.data.get("constat", ""), request.FILES.get("preuve"),
                                       _date(request.data.get("date_controle")), str(request.data.get("creer_recommandation", "")).lower() in ("1", "true"),
                                       User.objects.filter(pk=request.data.get("responsable")).first() if request.data.get("responsable") else None, _date(request.data.get("echeance")))
        journaliser(request, "VALIDATE", e, changements={"resultat": e.resultat})
        return Response(ExecutionSerializer(e).data, status=201)

    @action(detail=True, methods=["post"])
    def automatique(self, request, pk=None):
        e = services.executer_automatique(request.user, self.get_object())
        journaliser(request, "VALIDATE", e, changements={"resultat": e.resultat})
        return Response(ExecutionSerializer(e).data, status=201)

    @action(detail=False, methods=["get"])
    def en_retard(self, request):
        return Response([{"id": p.pk, "code": p.code, "libelle": p.libelle, "due": due} for p, due in services.controles_en_retard()])


# ---------------------------------------------------------------- Rapports
class RapportSerializer(serializers.ModelSerializer):
    type_libelle = serializers.CharField(source="get_type_rapport_display", read_only=True)
    genere_par_nom = serializers.SerializerMethodField()

    class Meta:
        model = RapportPeriodique
        fields = ["id", "type_rapport", "type_libelle", "titre", "du", "au", "fichier_pdf", "fichier_xlsx", "indicateurs", "genere_par_nom", "genere_le"]

    def get_genere_par_nom(self, o):
        return nom(o.genere_par)


class RapportViewSet(viewsets.ReadOnlyModelViewSet):
    queryset = RapportPeriodique.objects.select_related("genere_par")
    serializer_class = RapportSerializer
    permission_classes = [FinanceLecture]

    @action(detail=False, methods=["post"])
    def generer(self, request):
        if not (acces_complet(request.user) or est_encadrement_finance(request.user)):
            raise PermissionDenied("Réservé à l'encadrement du pôle financier.")
        d = request.data
        r = services.generer_rapport(request.user, d.get("type_rapport"), _date(d.get("du")), _date(d.get("au")), _date(d.get("reference")))
        journaliser(request, "CREATE", r)
        return Response(self.get_serializer(r).data, status=201)

    @action(detail=True, methods=["get"])
    def telecharger(self, request, pk=None):
        r = self.get_object()
        fmt = request.query_params.get("fmt", "pdf")
        fichier = r.fichier_pdf if fmt == "pdf" else r.fichier_xlsx
        if not fichier:
            raise ValidationError({"detail": "Fichier indisponible."})
        return exports.reponse(fichier.read(), fichier.name.rsplit("/", 1)[-1], "application/pdf" if fmt == "pdf" else exports.XLSX)


class ExportIndicateursView(APIView):
    """Export immédiat (sans archivage) du rapport de la période, en PDF ou Excel."""

    permission_classes = [FinanceLecture]

    def get(self, request):
        du, au = services.periode_exercice(_date(request.query_params.get("au")))
        du = _date(request.query_params.get("du"), du)
        s = services.synthese(du, au)
        k = services.indicateurs(du, au, s)
        t = services.tendances(12, au)
        titre = f"Situation financière du {du:%d/%m/%Y} au {au:%d/%m/%Y}"
        if request.query_params.get("fmt") == "xlsx":
            return exports.reponse(exports.rapport_xlsx(titre, s, k, t, services.anomalies()), f"situation-{au}.xlsx", exports.XLSX)
        return exports.reponse(exports.rapport_pdf(titre, s, k, t, services.anomalies(), services.resume_audits()), f"situation-{au}.pdf", "application/pdf")
