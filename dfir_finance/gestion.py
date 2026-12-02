"""API du Lot 10 DFIR (/api/dfir/finances/gestion/). Matrice DFIR, module FINANCES (1 consultation, 2 saisie, 3 validation).
Les montants sont lus dans le système financier (Recettes, Dépenses) ; la DFIR y établit ses devis et y rattache ses documents."""
from django.http import HttpResponse
from django.shortcuts import get_object_or_404
from django.utils import timezone
from rest_framework import permissions
from rest_framework.exceptions import PermissionDenied, ValidationError
from rest_framework.response import Response
from rest_framework.views import APIView

from dfir_socle import services as socle
from workflow import engine
from workflow.audit import journaliser

from . import services
from .models import LienFinancierDFIR, PropositionTarif

MODULE = "FINANCES"


def _nom(u):
    return (u.get_full_name() or u.username) if u else None


def _exiger(request, n):
    if socle.niveau(request.user, MODULE) < n:
        raise PermissionDenied("Droits insuffisants sur le suivi financier de la DFIR.")


def _annee(request):
    a = request.query_params.get("annee")
    if a in (None, "", "toutes"):
        return None
    try:
        return int(a)
    except ValueError:
        raise ValidationError({"annee": "Année invalide."})


class Lecture(permissions.BasePermission):
    def has_permission(self, request, view):
        u = request.user
        return bool(u and u.is_authenticated and socle.peut(u, MODULE, 1 if request.method in permissions.SAFE_METHODS else 2))


def _devis_dfir(pk):
    from revenue.models import Devis

    return get_object_or_404(Devis, pk=pk, direction=socle.direction_dfir())


def _devis_json(d):
    liens = list(d.liens_dfir.all())
    return {"id": d.pk, "numero": d.numero, "objet": d.objet, "client": d.tiers.raison_sociale, "date": d.date_devis, "validite": d.date_validite,
            "statut": d.statut, "statut_libelle": d.get_statut_display(), "montant_ht": d.montant_ht, "montant_ttc": d.montant_ttc, "motif_rejet": d.motif_rejet,
            "titre": getattr(getattr(d, "titre", None), "numero", None), "cree_par": _nom(d.cree_par),
            "activites": [services.libelle_activite(c, getattr(l, champ)) for l in liens for c, (champ, _) in services.ACTIVITES.items() if getattr(l, f"{champ}_id")],
            "actions": [{"code": c, "libelle": lib} for c, lib in services.actions_devis(d)]}


class ReferencesView(APIView):
    permission_classes = [Lecture]

    def get(self, request):
        from dfir_assistance.models import DemandeAssistance, MissionAssistance
        from dfir_formations.models import DemandeFormation
        from dfir_innovation.models import ProjetInnovation
        from dfir_recherche.models import ProjetRecherche
        from expenses.models import DossierDepense
        from referentiels.models import Tiers
        from revenue.models import CATEGORIES, Devis, Prestation, TitreRecette

        dfir = socle.direction_dfir()
        annee = timezone.localdate().year
        acts = []
        for s in services._sessions().filter(date_debut__year__gte=annee - 1):
            acts.append({"type": "session", "id": s.pk, "libelle": services.libelle_activite("session", s)})
        for code, qs in (("demande_formation", DemandeFormation.objects.exclude(statut="REJETEE")), ("mission", MissionAssistance.objects.exclude(statut="ANNULEE")),
                         ("demande_assistance", DemandeAssistance.objects.all()), ("projet_recherche", ProjetRecherche.objects.exclude(statut="REJETE")),
                         ("projet_innovation", ProjetInnovation.objects.exclude(statut="ABANDONNE"))):
            acts += [{"type": code, "id": o.pk, "libelle": services.libelle_activite(code, o)} for o in qs[:300]]
        return Response({
            "niveau": socle.niveau(request.user, MODULE), "annee": annee, "annees": list(range(annee, annee - 5, -1)),
            "types": [{"code": c, "libelle": l} for c, (_, l) in services.ACTIVITES.items()], "activites": acts,
            "categories_couts": [{"code": c, "libelle": l} for c, l in services.CATEGORIES], "categories_prestation": [{"code": c, "libelle": l} for c, l in CATEGORIES],
            "prestations": [{"id": p.pk, "libelle": p.libelle, "unite": p.unite, "tarif": p.tarif_a()} for p in Prestation.objects.filter(direction=dfir, actif=True)],
            "clients": [{"id": t.pk, "libelle": t.raison_sociale} for t in Tiers.objects.filter(actif=True, bloque=False).exclude(type_tiers="FOURNISSEUR").order_by("raison_sociale")[:500]],
            "devis": [{"id": d.pk, "libelle": f"{d.numero} · {d.objet}"} for d in Devis.objects.filter(direction=dfir).exclude(statut__in=("ANNULE", "REJETE"))[:300]],
            "titres": [{"id": t.pk, "libelle": f"{t.numero} · {t.libelle}"} for t in TitreRecette.objects.filter(direction=dfir, statut__in=services.TITRES_ACTIFS)[:300]],
            "dossiers": [{"id": d.pk, "libelle": f"{d.numero} · {d.objet}", "type": d.type_depense} for d in
                         DossierDepense.objects.filter(direction=dfir).exclude(statut__in=services.DOSSIERS_EXCLUS).order_by("-created_at")[:300]],
        })


class TableauView(APIView):
    permission_classes = [Lecture]

    def get(self, request):
        return Response(services.tableau(_annee(request)))


class RentabiliteView(APIView):
    permission_classes = [Lecture]

    def get(self, request):
        return Response(services.rentabilite(_annee(request)))


class RecouvrementView(APIView):
    permission_classes = [Lecture]

    def get(self, request):
        return Response(services.recouvrement(_annee(request)))


class ActiviteView(APIView):
    permission_classes = [Lecture]

    def get(self, request, code, pk):
        return Response(services.synthese(code, services.activite(code, pk), detail=True))


class DevisActiviteView(APIView):
    """Établit un devis (module Recettes) pour l'activité et l'y rattache. Lignes : [{prestation?, libelle, quantite, prix_unitaire_ht?, remise_pct?}]."""
    permission_classes = [Lecture]

    def post(self, request, code, pk):
        from referentiels.models import Tiers

        _exiger(request, 2)
        o = services.activite(code, pk)
        p = request.data
        tiers = get_object_or_404(Tiers, pk=p["tiers"]) if p.get("tiers") else None
        lignes = [{k: v for k, v in l.items() if k in ("prestation", "libelle", "quantite", "prix_unitaire_ht", "remise_pct") and v not in ("", None)} for l in (p.get("lignes") or [])]
        d = services.creer_devis(request.user, code, o, lignes=lignes, objet=p.get("objet") or "", notes=p.get("notes") or "", tiers=tiers,
                                 date_validite=p.get("date_validite") or None)
        journaliser(request, "CREATE", d, changements={"activite": services.libelle_activite(code, o), "montant_ttc": str(d.montant_ttc)})
        return Response(_devis_json(d), status=201)


class RattacherView(APIView):
    permission_classes = [Lecture]

    def post(self, request, code, pk):
        from expenses.models import DossierDepense
        from revenue.models import Devis, TitreRecette

        _exiger(request, 2)
        o = services.activite(code, pk)
        p = request.data
        modele = {"devis": Devis, "titre": TitreRecette, "dossier": DossierDepense}.get(p.get("document"))
        if modele is None:
            raise ValidationError({"document": "Document inconnu."})
        doc = get_object_or_404(modele, pk=p.get("id"))
        l = services.rattacher(request.user, code, o, **{p["document"]: doc}, part_pct=p.get("part_pct") or 100)
        journaliser(request, "CREATE", l, changements={"document": doc.numero, "activite": services.libelle_activite(code, o), "part_pct": str(l.part_pct)})
        return Response({"id": l.pk}, status=201)


class LienView(APIView):
    permission_classes = [Lecture]

    def delete(self, request, pk):
        _exiger(request, 2)
        l = get_object_or_404(LienFinancierDFIR, pk=pk)
        if l.devis_id and l.devis.statut not in ("BROUILLON", "ANNULE", "REJETE"):
            raise ValidationError({"detail": "Un devis validé reste rattaché à son activité (annulez-le dans le module Recettes si nécessaire)."})
        journaliser(request, "DELETE", l)
        l.delete()
        return Response(status=204)


class DevisListeView(APIView):
    permission_classes = [Lecture]

    def get(self, request):
        from revenue.models import Devis

        qs = Devis.objects.filter(direction=socle.direction_dfir()).select_related("tiers", "cree_par", "titre").prefetch_related("liens_dfir")
        if request.query_params.get("statut"):
            qs = qs.filter(statut=request.query_params["statut"])
        a = _annee(request)
        if a:
            qs = qs.filter(date_devis__year=a)
        return Response([_devis_json(d) for d in qs.order_by("-date_devis", "-id")[:300]])


class DevisAgirView(APIView):
    permission_classes = [Lecture]

    def post(self, request, pk):
        _exiger(request, 2)
        d = _devis_dfir(pk)
        code = request.data.get("action")
        services.agir_devis(d, request.user, code, request)
        d.refresh_from_db()
        journaliser(request, "UPDATE", d, changements={"action": code, "statut": d.statut})
        return Response(_devis_json(d))


class DevisPdfView(APIView):
    permission_classes = [Lecture]

    def get(self, request, pk):
        from revenue import exports

        d = _devis_dfir(pk)
        rep = HttpResponse(exports.devis_pdf(d), content_type="application/pdf")
        rep["Content-Disposition"] = f'inline; filename="devis-{d.numero or d.pk}.pdf"'
        return rep


def _proposition_json(p):
    return {"id": p.pk, "prestation": p.prestation.libelle if p.prestation_id else p.nouvelle_prestation, "nouvelle": not p.prestation_id or bool(p.nouvelle_prestation),
            "montant_ht": p.montant_ht, "date_effet": p.date_effet, "justification": p.justification, "statut": p.statut, "statut_libelle": p.get_statut_display(),
            "motif": p.motif, "propose_par": _nom(p.propose_par), "date": p.created_at.date(),
            "etape": _etape(p.instance_validation) if p.statut == "EN_VALIDATION" else None}


def _etape(i):
    e = engine.etape_courante(i) if i and i.statut == "EN_COURS" else None
    return e.libelle if e else None


class TarifsView(APIView):
    permission_classes = [Lecture]

    def get(self, request):
        return Response({"catalogue": services.catalogue(),
                         "propositions": [_proposition_json(p) for p in PropositionTarif.objects.select_related("prestation", "propose_par", "instance_validation")[:200]]})

    def post(self, request):
        _exiger(request, 2)
        p = services.proposer_tarif(request.user, request.data, request)
        journaliser(request, "CREATE", p, changements={"montant_ht": str(p.montant_ht)})
        p.refresh_from_db()
        return Response(_proposition_json(p), status=201)
