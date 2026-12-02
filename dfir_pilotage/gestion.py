"""API de pilotage de la DFIR (/api/dfir/pilotage/). Lecture : fonctions DFIR (matrice, module PILOTAGE) ou Direction générale ; objectifs et accès externes : directeur ou DG."""
from django.http import HttpResponse
from django.shortcuts import get_object_or_404
from django.utils import timezone
from rest_framework import permissions
from rest_framework.exceptions import PermissionDenied, ValidationError
from rest_framework.response import Response
from rest_framework.views import APIView

from workflow.audit import journaliser

from . import kpis, rapports, services
from .models import SCOPES, CleApiExterne, ObjectifAnnuel


class Connecte(permissions.BasePermission):
    def has_permission(self, request, view):
        return bool(request.user and request.user.is_authenticated)


def _annee(request):
    a = request.query_params.get("annee")
    if a in (None, ""):
        return timezone.localdate().year
    try:
        return int(a)
    except (TypeError, ValueError):
        raise ValidationError({"annee": "Année invalide."})


def categories_autorisees(user):
    if services.direction_generale(user):
        return {c for c, _ in kpis.CATEGORIES}
    out = set()
    for p in services.profils_de(user):
        out |= set(services.PROFILS[p][1])
    return out


class ReferencesView(APIView):
    permission_classes = [Connecte]

    def get(self, request):
        services.exiger_lecture(request.user)
        u, annee = request.user, timezone.localdate().year
        autorisees = categories_autorisees(u)
        return Response({"profils": [{"code": p, "libelle": services.PROFILS[p][0]} for p in services.profils_de(u)],
                         "categories": [{"code": c, "libelle": l} for c, l in kpis.CATEGORIES if c in autorisees], "annee": annee, "annees": list(range(annee + 1, annee - 5, -1)),
                         "services": list(services.SERVICES), "peut_valider": services.direction_generale(u) or services.niveau(u) >= 3,
                         "scopes": [{"code": c, "libelle": l} for c, l in SCOPES], "nombre_indicateurs": len(kpis.INDICATEURS), "seuil_bonne_voie": float(services.SEUIL_BONNE_VOIE)})


class TableauView(APIView):
    permission_classes = [Connecte]

    def get(self, request):
        u = request.user
        profil = request.query_params.get("profil") or (services.profils_de(u) or [None])[0]
        if not profil:
            raise PermissionDenied("Aucun tableau de bord n'est associé à vos fonctions.")
        return Response(services.tableau(u, profil, _annee(request)))


class IndicateursView(APIView):
    """Catalogue des indicateurs avec leur valeur pour l'année (ou la période début-fin), limité aux catégories accessibles."""
    permission_classes = [Connecte]

    def get(self, request):
        services.exiger_lecture(request.user)
        p = request.query_params
        debut = fin = None
        try:
            if p.get("debut") and p.get("fin"):
                from datetime import date

                debut, fin = date.fromisoformat(p["debut"]), date.fromisoformat(p["fin"])
        except ValueError:
            raise ValidationError({"periode": "Dates invalides (AAAA-MM-JJ)."})
        res = kpis.calculer(_annee(request), debut, fin)
        autorisees = categories_autorisees(request.user)
        ind = [i for i in res["indicateurs"] if i["categorie"] in autorisees and (not p.get("categorie") or i["categorie"] == p["categorie"])]
        return Response({"annee": res["annee"], "debut": res["debut"], "fin": res["fin"], "total": len(ind), "indicateurs": ind})


class ObjectifsView(APIView):
    permission_classes = [Connecte]

    def get(self, request):
        services.exiger_lecture(request.user)
        annee = _annee(request)
        autorisees = categories_autorisees(request.user)
        return Response({"annee": annee, "objectifs": [o for o in services.suivi_objectifs(annee) if o["categorie"] in autorisees]})

    def post(self, request):
        d = request.data
        o = services.definir_objectif(request.user, d.get("annee") or timezone.localdate().year, d.get("indicateur"), d.get("cible"), d.get("commentaire", ""))
        journaliser(request, "UPDATE", o, changements={"indicateur": o.indicateur, "cible": str(o.cible), "annee": o.annee})
        return Response({"id": o.pk}, status=201)


class ObjectifDetailView(APIView):
    permission_classes = [Connecte]

    def delete(self, request, pk):
        services.exiger_validation(request.user)
        o = get_object_or_404(ObjectifAnnuel, pk=pk)
        journaliser(request, "DELETE", o, changements={"indicateur": o.indicateur, "annee": o.annee})
        o.delete()
        return Response(status=204)


def _rapport(request, source):
    u = request.user
    p = source
    r = rapports.construire(u, p.get("periodicite"), p.get("annee") or timezone.localdate().year, p.get("periode"), p.get("portee") or "direction", p.get("cible"))
    autorisees = categories_autorisees(u)
    if any(i["categorie"] not in autorisees for i in r["indicateurs"]) or (r["projet"] and "FINANCES" not in autorisees):
        raise PermissionDenied("Ce rapport couvre des activités qui ne relèvent pas de vos fonctions.")
    return r


class RapportTelechargerView(APIView):
    permission_classes = [Connecte]

    def get(self, request):
        r = _rapport(request, request.query_params)
        fmt = request.query_params.get("fmt", "pdf")
        if fmt not in ("pdf", "xlsx"):
            raise ValidationError({"format": "Formats disponibles : pdf, xlsx (Word après ajout de la bibliothèque correspondante)."})
        nom = f"rapport-dfir-{r['periodicite']}-{r['debut']:%Y-%m}-{r['portee']}.{fmt}"
        rep = HttpResponse(rapports.pdf(r) if fmt == "pdf" else rapports.xlsx(r),
                           content_type="application/pdf" if fmt == "pdf" else "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")
        rep["Content-Disposition"] = f'inline; filename="{nom}"' if fmt == "pdf" else f'attachment; filename="{nom}"'
        journaliser(request, "OTHER", None, modele="dfir_pilotage.Rapport", objet_repr=r["titre"], changements={"format": fmt, "portee": r["portee_libelle"]})
        return rep


class RapportArchiverView(APIView):
    permission_classes = [Connecte]

    def post(self, request):
        r = _rapport(request, request.data)
        d = rapports.archiver(request.user, r)
        journaliser(request, "CREATE", d, changements={"rapport": r["titre"]})
        return Response({"document": d.pk, "reference": d.reference, "titre": d.titre, "version": d.version}, status=201)


def _cle_json(c):
    return {"id": c.pk, "nom": c.nom, "prefixe": c.prefixe, "scopes": c.scopes, "actif": c.actif, "expire_le": c.expire_le, "derniere_utilisation": c.derniere_utilisation,
            "nombre_appels": c.nombre_appels, "created_at": c.created_at}


class ClesView(APIView):
    permission_classes = [Connecte]

    def get(self, request):
        services.exiger_validation(request.user)
        return Response([_cle_json(c) for c in CleApiExterne.objects.all()])

    def post(self, request):
        services.exiger_validation(request.user)
        d = request.data
        nom, scopes = (d.get("nom") or "").strip(), d.get("scopes") or []
        if not nom:
            raise ValidationError({"nom": "Nommez le système externe (ex. SIRH du LANEMA)."})
        if not scopes or any(s not in dict(SCOPES) for s in scopes):
            raise ValidationError({"scopes": "Choisissez au moins un périmètre parmi : " + ", ".join(dict(SCOPES))})
        c, cle = CleApiExterne.generer(nom, scopes, request.user, d.get("expire_le") or None)
        journaliser(request, "CREATE", c, changements={"nom": nom, "scopes": scopes})
        return Response({**_cle_json(c), "cle": cle, "avertissement": "Conservez cette clé : elle ne sera plus affichée."}, status=201)


class CleRevoquerView(APIView):
    permission_classes = [Connecte]

    def post(self, request, pk):
        services.exiger_validation(request.user)
        c = get_object_or_404(CleApiExterne, pk=pk)
        c.actif = False
        c.save(update_fields=["actif"])
        journaliser(request, "UPDATE", c, changements={"actif": False})
        return Response(_cle_json(c))
