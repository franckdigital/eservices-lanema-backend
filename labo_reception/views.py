"""API des lots A2 et A3 (/api/labo/reception/). Droits du portail du laboratoire : echantillons.view/manage (réception), essais.view/manage (programmation)."""
from datetime import date

from django.contrib.auth.models import User
from django.db.models import Q
from django.http import FileResponse, HttpResponse
from django.shortcuts import get_object_or_404
from django.utils import timezone
from rest_framework import permissions
from rest_framework.exceptions import PermissionDenied, ValidationError
from rest_framework.parsers import FormParser, JSONParser, MultiPartParser
from rest_framework.response import Response
from rest_framework.views import APIView

from clients.models import ClientProfile
from clients.permissions_catalog import user_has_permission
from facturation.models import DemandeAnalyse
from labo_referentiels.models import MethodeAnalyse, Matrice, ParametreAnalytique
from laboratoires.models import Laboratoire
from qualite.models import Echantillon
from workflow.audit import journaliser

from . import etiquettes, services
from .models import AnalyseDemandee, MouvementEchantillon, PieceEchantillon, ReceptionEchantillon


def droit(lecture, ecriture):
    class _Droit(permissions.BasePermission):
        def has_permission(self, request, view):
            u = request.user
            if not (u and u.is_authenticated):
                return False
            return user_has_permission(u, lecture if request.method in permissions.SAFE_METHODS else ecriture)

    return _Droit


Registre, Programmation = droit("echantillons.view", "echantillons.manage"), droit("essais.view", "essais.manage")


def _nom(u):
    return (u.get_full_name() or u.username) if u else None


def _date(valeur, champ):
    if valeur in (None, ""):
        return None
    try:
        return date.fromisoformat(str(valeur)[:10])
    except ValueError:
        raise ValidationError({champ: "Date invalide (AAAA-MM-JJ)."})


# ---------------------------------------------------------------- Représentations
def analyse_json(a):
    jour = timezone.localdate()
    return {"id": a.pk, "echantillon": a.echantillon_id, "echantillon_code": a.echantillon.code_echantillon, "designation": a.echantillon.designation, "libelle": a.libelle,
            "methode": a.methode.code if a.methode_id else None, "service": a.service_id, "service_nom": a.service.nom if a.service_id else None, "technicien": a.technicien_id,
            "technicien_nom": _nom(a.technicien), "priorite": a.priorite, "statut": a.statut, "statut_libelle": a.get_statut_display(), "date_prevue": a.date_prevue, "date_limite": a.date_limite,
            "date_debut": a.date_debut, "date_fin": a.date_fin, "en_retard": a.en_retard, "jours_retard": (jour - a.date_limite).days if a.en_retard else 0, "motif": a.motif_suspension,
            "complementaire": a.complementaire, "motif_complement": a.motif_complement, "origine": a.origine.libelle if a.origine_id else None, "essai": a.essai.numero if a.essai_id else None}


def echantillon_json(e, detail=False):
    r = getattr(e, "reception", None)
    analyses = list(e.analyses.all())
    out = {"id": e.pk, "code": e.code_echantillon, "designation": e.designation, "type_echantillon": e.type_echantillon, "quantite": e.quantite, "statut": e.statut, "statut_libelle": e.get_statut_display(),
           "date_reception": e.date_reception, "emplacement": e.emplacement_stockage, "demande": str(e.demande) if e.demande_id else None, "demande_id": e.demande_id,
           "matrice": r.matrice.libelle if r and r.matrice_id else None, "decision": r.decision if r else None, "decision_libelle": r.get_decision_display() if r else None,
           "client_informe": bool(r and r.client_informe_le), "nb_analyses": len([a for a in analyses if a.statut != "ANNULEE"]), "nb_ouvertes": len([a for a in analyses if a.statut in AnalyseDemandee.OUVERTES]),
           "nb_en_retard": len([a for a in analyses if a.en_retard])}
    if detail:
        out.update({"provenance": e.lieu_prelevement, "prelevement_par": e.prelevement_par, "date_prelevement": e.date_prelevement, "numero_lot": e.numero_lot, "etat": e.etat, "etat_precision": e.etat_precision,
                    "description": e.description, "lien": etiquettes.lien_fiche(e),
                    "reception": ({"receptionnaire": _nom(r.receptionnaire), "date_heure": r.date_heure_reception, "conditionnement": r.conditionnement, "quantite_suffisante": r.quantite_suffisante,
                                   "conditionnement_conforme": r.conditionnement_conforme, "etat_conforme": r.etat_conforme, "delai_conforme": r.delai_conforme, "observations": r.observations,
                                   "motif_refus": r.motif_refus, "refuse_le": r.refuse_le, "refuse_par": _nom(r.refuse_par), "client_informe_le": r.client_informe_le, "non_conformites": r.non_conformites} if r else None),
                    "pieces": [{"id": p.pk, "type": p.type_piece, "type_libelle": p.get_type_piece_display(), "nom": p.nom_original, "taille": p.taille, "legende": p.legende, "par": _nom(p.ajoute_par),
                                "date": p.created_at, "est_image": p.nom_original.lower().endswith((".jpg", ".jpeg", ".png", ".webp"))} for p in e.pieces.all()],
                    "mouvements": [{"id": m.pk, "type": m.type_mouvement, "type_libelle": m.get_type_mouvement_display(), "date": m.date_heure, "de": m.de_emplacement, "vers": m.vers_emplacement,
                                    "service": m.service.nom if m.service_id else None, "agent": _nom(m.agent), "commentaire": m.commentaire} for m in e.mouvements.select_related("service", "agent")],
                    "analyses": [analyse_json(a) for a in analyses]})
    return out


def _base():
    return Echantillon.objects.select_related("demande", "reception__matrice", "reception__receptionnaire", "reception__refuse_par").prefetch_related("analyses__service", "analyses__technicien", "analyses__echantillon")


def _un(pk):
    return get_object_or_404(_base(), pk=pk)


# ---------------------------------------------------------------- Registre des échantillons (A2)
class EchantillonsView(APIView):
    permission_classes = [Registre]
    parser_classes = [JSONParser]

    def get(self, request):
        p, qs = request.query_params, _base()
        if p.get("q"):
            qs = qs.filter(Q(code_echantillon__icontains=p["q"]) | Q(designation__icontains=p["q"]) | Q(lieu_prelevement__icontains=p["q"]) | Q(numero_lot__icontains=p["q"]))
        if p.get("statut"):
            qs = qs.filter(statut=p["statut"])
        if p.get("decision"):
            qs = qs.filter(reception__decision=p["decision"])
        if p.get("service"):
            qs = qs.filter(analyses__service_id=p["service"]).distinct()
        if p.get("du"):
            qs = qs.filter(date_reception__gte=_date(p["du"], "du"))
        if p.get("au"):
            qs = qs.filter(date_reception__lte=_date(p["au"], "au"))
        return Response([echantillon_json(e) for e in qs.order_by("-created_at")[:300]])

    def post(self, request):
        d = dict(request.data)
        d["matrice"] = get_object_or_404(Matrice, pk=d["matrice"]) if d.get("matrice") else None
        d["demande"] = get_object_or_404(DemandeAnalyse, pk=d["demande"]) if d.get("demande") else None
        d["date_prelevement"] = _date(d.get("date_prelevement"), "date_prelevement")
        analyses = []
        for a in d.get("analyses") or []:
            analyses.append({**a, "service": get_object_or_404(Laboratoire, pk=a["service"]) if a.get("service") else None})
        d["analyses"] = analyses
        e = services.recevoir(request.user, d)
        journaliser(request, "CREATE", e, changements={"code": e.code_echantillon, "decision": e.reception.decision})
        return Response(echantillon_json(_un(e.pk), True), status=201)


class EchantillonView(APIView):
    permission_classes = [Registre]

    def get(self, request, pk):
        return Response(echantillon_json(_un(pk), True))


class RefusView(APIView):
    permission_classes = [Registre]

    def post(self, request, pk):
        e = services.refuser(_un(pk), request.user, request.data.get("motif"))
        journaliser(request, "UPDATE", e, changements={"statut": "REJETE"})
        return Response(echantillon_json(_un(e.pk), True))


class InformerClientView(APIView):
    permission_classes = [Registre]

    def post(self, request, pk):
        r = services.informer_client(_un(pk), request.user)
        journaliser(request, "UPDATE", _un(pk), changements={"client_informe": True})
        return Response({**r, "echantillon": echantillon_json(_un(pk), True)})


class PiecesView(APIView):
    permission_classes = [Registre]
    parser_classes = [MultiPartParser, FormParser]

    def post(self, request, pk):
        e = _un(pk)
        fichier = request.FILES.get("fichier")
        if not fichier:
            raise ValidationError({"fichier": "Fichier requis."})
        p = services.ajouter_piece(e, fichier, request.data.get("type_piece") or "PHOTO", request.data.get("legende", ""), request.user)
        journaliser(request, "CREATE", p, changements={"echantillon": e.code_echantillon, "fichier": p.nom_original})
        return Response(echantillon_json(_un(pk), True), status=201)


class PieceView(APIView):
    permission_classes = [Registre]

    def get(self, request, pk, piece):
        p = get_object_or_404(PieceEchantillon, pk=piece, echantillon_id=pk)
        return FileResponse(p.fichier.open("rb"), as_attachment=False, filename=p.nom_original or f"piece-{p.pk}")

    def delete(self, request, pk, piece):
        p = get_object_or_404(PieceEchantillon, pk=piece, echantillon_id=pk)
        journaliser(request, "DELETE", p, changements={"echantillon": p.echantillon.code_echantillon})
        p.delete()
        return Response(status=204)


class MouvementsView(APIView):
    permission_classes = [Registre]

    def post(self, request, pk):
        d = request.data
        service = get_object_or_404(Laboratoire, pk=d["service"]) if d.get("service") else None
        e = _un(pk)
        m = services.deplacer(e, request.user, d.get("type_mouvement"), (d.get("vers") or "")[:255], service, d.get("commentaire") or "")
        journaliser(request, "UPDATE", e, changements={"mouvement": m.type_mouvement, "vers": m.vers_emplacement})
        return Response(echantillon_json(_un(pk), True), status=201)


class EtiquetteView(APIView):
    permission_classes = [Registre]

    def get(self, request, pk):
        e = _un(pk)
        rep = HttpResponse(etiquettes.etiquettes_pdf([e]), content_type="application/pdf")
        rep["Content-Disposition"] = f'inline; filename="etiquette-{e.code_echantillon}.pdf"'
        return rep


class EtiquettesView(APIView):
    """Planche d'étiquettes pour plusieurs échantillons : {"ids": [1, 2, ...]} (60 au plus)."""

    permission_classes = [Registre]

    def post(self, request):
        ids = request.data.get("ids") or []
        if not ids or len(ids) > 60:
            raise ValidationError({"ids": "Choisissez de 1 à 60 échantillons."})
        liste = list(_base().filter(pk__in=ids).order_by("id"))
        if not liste:
            raise ValidationError({"ids": "Aucun échantillon trouvé."})
        rep = HttpResponse(etiquettes.etiquettes_pdf(liste), content_type="application/pdf")
        rep["Content-Disposition"] = 'inline; filename="etiquettes.pdf"'
        return rep


# ---------------------------------------------------------------- Analyses et programmation (A3)
class AnalysesEchantillonView(APIView):
    """Ajoute une analyse du catalogue à l'échantillon (ou une analyse complémentaire : {"complement_de": id, "motif_complement": "..."})."""

    permission_classes = [Programmation]

    def post(self, request, pk):
        e, d = _un(pk), request.data
        origine = get_object_or_404(AnalyseDemandee, pk=d["complement_de"], echantillon=e) if d.get("complement_de") else None
        service = get_object_or_404(Laboratoire, pk=d["service"]) if d.get("service") else None
        a = services.ajouter_analyse(e, request.user, {"methode": d.get("methode"), "parametre": d.get("parametre"), "service": service, "priorite": d.get("priorite")}, origine, d.get("motif_complement", ""))
        journaliser(request, "CREATE", a, changements={"echantillon": e.code_echantillon, "complementaire": a.complementaire})
        return Response(analyse_json(a), status=201)


class AnalysesView(APIView):
    permission_classes = [Programmation]

    def get(self, request):
        p = request.query_params
        qs = AnalyseDemandee.objects.select_related("echantillon", "service", "technicien", "methode", "essai", "origine")
        if p.get("statut"):
            qs = qs.filter(statut__in=p["statut"].split(","))
        elif p.get("ouvertes"):
            qs = qs.filter(statut__in=AnalyseDemandee.OUVERTES)
        for cle, champ in (("service", "service_id"), ("technicien", "technicien_id"), ("echantillon", "echantillon_id"), ("priorite", "priorite")):
            if p.get(cle):
                qs = qs.filter(**{champ: p[cle]})
        if p.get("mes"):
            qs = qs.filter(technicien=request.user)
        if p.get("retard"):
            qs = qs.filter(statut__in=AnalyseDemandee.OUVERTES, date_limite__lt=timezone.localdate())
        if p.get("q"):
            qs = qs.filter(Q(libelle__icontains=p["q"]) | Q(echantillon__code_echantillon__icontains=p["q"]))
        return Response([analyse_json(a) for a in qs.order_by("date_limite", "-priorite", "id")[:400]])


def _analyse(pk):
    return get_object_or_404(AnalyseDemandee.objects.select_related("echantillon", "service", "technicien", "methode", "essai", "origine"), pk=pk)


class AnalyseActionView(APIView):
    """Actions du cycle de vie : programmer, demarrer, suspendre, reprendre, terminer, annuler."""

    permission_classes = [Programmation]

    def post(self, request, pk, action):
        a, d, u = _analyse(pk), request.data, request.user
        if action == "programmer":
            tech = get_object_or_404(User, pk=d["technicien"]) if d.get("technicien") else None
            service = get_object_or_404(Laboratoire, pk=d["service"]) if d.get("service") else None
            services.programmer(a, u, tech, service, _date(d.get("date_prevue"), "date_prevue"), _date(d.get("date_limite"), "date_limite"), d.get("delai_jours_ouvres") if d.get("delai_jours_ouvres") not in ("", None) else None, d.get("priorite"))
        elif action == "demarrer":
            self._propre(a, u)
            services.demarrer(a, u)
        elif action == "suspendre":
            services.suspendre(a, u, d.get("motif"))
        elif action == "reprendre":
            services.reprendre(a, u)
        elif action == "terminer":
            self._propre(a, u)
            services.terminer(a, u)
        elif action == "annuler":
            services.annuler(a, u, d.get("motif"))
        else:
            raise ValidationError({"action": "Action inconnue."})
        journaliser(request, "UPDATE", a, changements={"action": action, "statut": a.statut})
        return Response(analyse_json(_analyse(pk)))

    @staticmethod
    def _propre(a, u):
        """Un technicien ne démarre et ne termine que ses propres analyses ; un gestionnaire ou un administrateur peut le faire pour tous."""
        role = getattr(getattr(u, "client_profile", None), "role", None)
        if role == "TECHNICIEN" and a.technicien_id not in (None, u.pk):
            raise PermissionDenied("Cette analyse est affectée à un autre technicien.")


class ChargeView(APIView):
    permission_classes = [Programmation]

    def get(self, request):
        return Response(services.charge())


class PlanningView(APIView):
    """Analyses programmées entre deux dates, regroupées par jour (?du=&au=, défaut : la semaine à venir)."""

    permission_classes = [Programmation]

    def get(self, request):
        p = request.query_params
        du = _date(p.get("du"), "du") or timezone.localdate()
        au = _date(p.get("au"), "au") or services.ajouter_jours_ouvres(du, 5)
        if au < du:
            raise ValidationError({"au": "La fin précède le début."})
        qs = AnalyseDemandee.objects.filter(statut__in=("PROGRAMMEE", "EN_COURS", "SUSPENDUE"), date_prevue__range=(du, au)).select_related("echantillon", "service", "technicien", "methode", "essai", "origine")
        for cle, champ in (("service", "service_id"), ("technicien", "technicien_id")):
            if p.get(cle):
                qs = qs.filter(**{champ: p[cle]})
        jours = {}
        for a in qs.order_by("date_prevue", "-priorite"):
            jours.setdefault(a.date_prevue.isoformat(), []).append(analyse_json(a))
        return Response({"du": du, "au": au, "jours": [{"date": j, "analyses": l} for j, l in sorted(jours.items())]})


class ReferencesView(APIView):
    permission_classes = [Registre]

    def get(self, request):
        u = request.user
        techniciens = User.objects.filter(client_profile__role__in=services.ROLES_TECHNIQUES, is_active=True).order_by("first_name", "last_name")
        return Response({
            "droits": {"receptionner": user_has_permission(u, "echantillons.manage"), "programmer": user_has_permission(u, "essais.manage"), "technicien": getattr(getattr(u, "client_profile", None), "role", None) == "TECHNICIEN"},
            "utilisateur": u.pk, "services": [{"id": s.pk, "nom": s.nom, "code": s.code} for s in Laboratoire.objects.all()],
            "techniciens": [{"id": t.pk, "nom": _nom(t)} for t in techniciens], "matrices": [{"id": m.pk, "libelle": m.libelle} for m in Matrice.objects.filter(actif=True)],
            "methodes": [{"id": m.pk, "code": m.code, "intitule": m.intitule, "valide": any(v.statut == "VALIDEE" for v in m.versions.all())} for m in MethodeAnalyse.objects.filter(actif=True).prefetch_related("versions")],
            "parametres": [{"id": x.pk, "libelle": x.libelle, "code": x.code} for x in ParametreAnalytique.objects.filter(actif=True)],
            "demandes": [{"id": x.pk, "libelle": str(x)} for x in DemandeAnalyse.objects.filter(statut__in=("EN_ATTENTE_ECHANTILLONS", "ECHANTILLONS_RECUS")).order_by("-id")[:100]],
            "types_mouvement": [{"code": c, "libelle": l} for c, l in MouvementEchantillon.TYPES if c not in ("RECEPTION", "REFUS")],
            "types_piece": [{"code": c, "libelle": l} for c, l in PieceEchantillon.TYPES], "priorites": [{"code": c, "libelle": l} for c, l in AnalyseDemandee.PRIORITES],
            "etats": ["SOLIDE", "LIQUIDE", "POUDRE", "PATE", "CRISTAUX", "AUTRES"],
        })

