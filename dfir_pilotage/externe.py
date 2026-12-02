"""DFIR - Lot 12 : API REST en lecture seule pour les systèmes externes (RH, laboratoire...) : /api/dfir/externe/v1/.
Accès par clé (en-tête X-API-Key) rattachée à des périmètres ; aucune donnée financière ni coordonnée personnelle n'est exposée."""
from django.contrib.auth.models import AnonymousUser
from django.db.models import F
from django.utils import timezone
from rest_framework import permissions
from rest_framework.authentication import BaseAuthentication
from rest_framework.exceptions import AuthenticationFailed, PermissionDenied
from rest_framework.response import Response
from rest_framework.views import APIView

from . import kpis
from .models import SCOPES, CleApiExterne


class CleApiAuthentication(BaseAuthentication):
    """Authentification par clé d'API : en-tête X-API-Key (ou Authorization: Api-Key ...). Une clé absente, invalide, révoquée ou expirée donne un 401."""

    def authenticate_header(self, request):
        return "X-API-Key"

    def authenticate(self, request):
        brut = request.headers.get("X-API-Key") or ""
        if not brut and request.headers.get("Authorization", "").lower().startswith("api-key "):
            brut = request.headers["Authorization"][8:].strip()
        if not brut:
            raise AuthenticationFailed("Clé d'API manquante : transmettez-la dans l'en-tête X-API-Key.")
        cle = CleApiExterne.objects.filter(empreinte=CleApiExterne.empreinte_de(brut), actif=True).first()
        if cle is None or (cle.expire_le and cle.expire_le < timezone.localdate()):
            raise AuthenticationFailed("Clé d'API invalide, révoquée ou expirée.")
        return AnonymousUser(), cle


class ExterneView(APIView):
    """Base : contrôle le périmètre de la vue et trace l'usage de la clé."""

    permission_classes = [permissions.AllowAny]
    authentication_classes = [CleApiAuthentication]
    scope = None

    def initial(self, request, *args, **kwargs):
        super().initial(request, *args, **kwargs)
        cle = request.auth
        if self.scope and self.scope not in cle.scopes:
            raise PermissionDenied(f"Cette clé n'a pas accès au périmètre « {self.scope} ».")
        CleApiExterne.objects.filter(pk=cle.pk).update(derniere_utilisation=timezone.now(), nombre_appels=F("nombre_appels") + 1)


def _annee(request):
    try:
        return int(request.query_params.get("annee") or timezone.localdate().year)
    except ValueError:
        from rest_framework.exceptions import ValidationError

        raise ValidationError({"annee": "Année invalide."})


class IndexView(ExterneView):
    def get(self, request):
        return Response({"api": "DFIR - LANEMA", "version": "v1", "perimetres": request.auth.scopes,
                         "ressources": [r["chemin"] for r in RESSOURCES if r["scope"] in request.auth.scopes], "documentation": "openapi.json"})


class IndicateursView(ExterneView):
    scope = "indicateurs"

    def get(self, request):
        res = kpis.calculer(_annee(request))
        cat = request.query_params.get("categorie")
        return Response({"annee": res["annee"], "indicateurs": [{"code": i["code"], "libelle": i["libelle"], "categorie": i["categorie"], "unite": i["unite"], "valeur": i["valeur"]}
                                                                 for i in res["indicateurs"] if not cat or i["categorie"] == cat]})


class SessionsView(ExterneView):
    scope = "sessions"

    def get(self, request):
        from dfir_formations.models import SessionFormation

        qs = SessionFormation.objects.filter(date_debut__year=_annee(request)).select_related("formation", "formateur", "entreprise").order_by("date_debut")
        if request.query_params.get("statut"):
            qs = qs.filter(statut=request.query_params["statut"])
        return Response([{"id": s.pk, "code": s.code, "formation": s.formation.titre, "reference_formation": s.formation.reference, "date_debut": s.date_debut, "date_fin_prevue": s.date_fin_prevue,
                          "statut": s.statut, "capacite_max": s.capacite_max, "inscrits": s.inscriptions.filter(statut="INSCRIT").count(),
                          "formateur": s.formateur.nom_complet if s.formateur else None, "entreprise": s.entreprise.nom if s.entreprise else None} for s in qs])


class MissionsView(ExterneView):
    scope = "missions"

    def get(self, request):
        from dfir_assistance.models import MissionAssistance

        qs = MissionAssistance.objects.filter(date_demande__year=_annee(request)).select_related("entreprise").order_by("date_demande")
        if request.query_params.get("statut"):
            qs = qs.filter(statut=request.query_params["statut"])
        return Response([{"id": m.pk, "reference": m.reference, "objet": m.objet, "entreprise": m.entreprise.nom, "statut": m.statut, "date_debut_prevue": m.date_debut_prevue,
                          "date_fin_prevue": m.date_fin_prevue, "lieu": m.lieu} for m in qs])


class IntervenantsView(ExterneView):
    scope = "intervenants"

    def get(self, request):
        from dfir_formateurs import services as sfo
        from dfir_formateurs.models import FormateurDFIR

        annee = _annee(request)
        out = []
        for f in FormateurDFIR.objects.filter(actif=True):
            st = sfo.statistiques(f, annee)
            out.append({"id": f.pk, "nom": f.nom_complet, "type": f.type_intervenant, "categorie": f.categorie, "annee": annee, "sessions": st["sessions"],
                        "autres_interventions": st["autres_interventions"], "heures_realisees": float(st["heures_realisees"])})
        return Response(out)


RESSOURCES = [
    {"chemin": "indicateurs/", "scope": "indicateurs", "resume": "Indicateurs de pilotage de la DFIR", "parametres": [("annee", "Année civile (défaut : année courante)"), ("categorie", "Catégorie d'indicateurs")],
     "exemple": {"annee": 2026, "indicateurs": [{"code": "nombre_sessions_realisees", "libelle": "Sessions réalisées", "categorie": "FORMATIONS", "unite": "nb", "valeur": 12.0}]}},
    {"chemin": "sessions/", "scope": "sessions", "resume": "Sessions de formation de l'année (sans données sur les participants)", "parametres": [("annee", "Année de début de la session"), ("statut", "PLANIFIEE, EN_COURS, TERMINEE, ANNULEE")],
     "exemple": [{"id": 1, "code": "SES-2026-0001", "formation": "Métrologie de base", "statut": "TERMINEE", "capacite_max": 15, "inscrits": 12, "formateur": "Jean Yao"}]},
    {"chemin": "missions/", "scope": "missions", "resume": "Missions d'assistance technique de l'année", "parametres": [("annee", "Année de la demande"), ("statut", "Statut de la mission")],
     "exemple": [{"id": 1, "reference": "MA-2026-0001", "objet": "Audit à blanc", "entreprise": "SIVOP Agro", "statut": "TERMINEE"}]},
    {"chemin": "intervenants/", "scope": "intervenants", "resume": "Formateurs et experts avec leurs heures réalisées (pour les systèmes RH)", "parametres": [("annee", "Année civile")],
     "exemple": [{"id": 1, "nom": "Alain Kacou", "type": "EXTERNE", "categorie": "FORMATEUR_EXPERT", "annee": 2026, "sessions": 2, "heures_realisees": 24.0}]},
]


class OpenApiView(APIView):
    """Description OpenAPI 3 de l'API externe (publique : elle ne contient aucune donnée)."""

    permission_classes = [permissions.AllowAny]
    authentication_classes = []

    def get(self, request):
        base = request.build_absolute_uri("/api/dfir/externe/v1/")
        paths = {"/": {"get": {"summary": "Périmètres de la clé et ressources disponibles", "security": [{"ApiKeyAuth": []}], "responses": {"200": {"description": "Ressources accessibles"}}}}}
        for r in RESSOURCES:
            paths["/" + r["chemin"]] = {"get": {"summary": r["resume"], "description": f"Périmètre requis : « {r['scope']} ».", "security": [{"ApiKeyAuth": []}],
                                                "parameters": [{"name": n, "in": "query", "required": False, "description": d, "schema": {"type": "string"}} for n, d in r["parametres"]],
                                                "responses": {"200": {"description": "Succès", "content": {"application/json": {"example": r["exemple"]}}},
                                                              "401": {"description": "Clé absente, invalide, révoquée ou expirée"}, "403": {"description": "Périmètre non autorisé pour cette clé"}}}}
        return Response({"openapi": "3.0.3", "info": {"title": "API externe de la DFIR - LANEMA", "version": "1.0.0",
                                                     "description": "Lecture seule. Clé fournie par le directeur de la DFIR ; chaque clé est limitée à des périmètres : " + ", ".join(f"{c} ({l})" for c, l in SCOPES) + "."},
                         "servers": [{"url": base.rstrip("/")}], "components": {"securitySchemes": {"ApiKeyAuth": {"type": "apiKey", "in": "header", "name": "X-API-Key"}}}, "paths": paths})
