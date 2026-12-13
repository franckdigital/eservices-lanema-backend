"""API des rapports en grille (/api/labo/rapports/) : modèles de rapport par service (paramètres, calculs, notes, signataires) et relevés de résultats.

Droits : consultation essais.view ou echantillons.view ; modèle referentiels.manage ; relevé essais.manage."""
from django.http import HttpResponse
from django.shortcuts import get_object_or_404
from rest_framework.exceptions import PermissionDenied
from rest_framework.response import Response
from rest_framework.views import APIView

from clients.permissions_catalog import user_has_permission
from labo_circuit.views import Lecture
from laboratoires.models import Laboratoire
from qualite.models import FETLaboratoire
from workflow.audit import journaliser

from . import pdf, services
from .models import CRITERES, MODES, ColonneReleve, LigneModele, LigneReleve, ModeleRapport, Releve, Signataire


def _exiger(user, code, message):
    if not user_has_permission(user, code):
        raise PermissionDenied(message)


def _nom(u):
    return (u.get_full_name() or u.username) if u else None


def _f(d):
    return None if d is None else format(d.normalize(), "f")


def ligne_json(l):
    return {"id": l.pk, "ordre": l.ordre, "code": l.code, "libelle": l.libelle, "unite": l.unite, "methode": l.methode, "critere_texte": l.critere_texte,
            "critere_type": l.critere_type, "critere_min": _f(l.critere_min), "critere_max": _f(l.critere_max), "accredite": l.accredite, "secondaire": l.secondaire,
            "decimales": l.decimales, "mode": l.mode, "entrees": l.entrees, "formule": l.formule, "parametre": l.parametre_id,
            **({"actif": l.actif} if isinstance(l, LigneModele) else {"valeurs": l.valeurs})}


def modele_json(m):
    return {"id": m.pk, "service": m.service_id, "service_nom": m.service.nom, "titre": m.titre, "code_document": m.code_document, "version": m.version,
            "date_creation": m.date_creation, "date_revision": m.date_revision, "reference_criteres": m.reference_criteres, "notes": m.notes,
            "conclusion_generale": m.conclusion_generale, "colonnes_par_page": m.colonnes_par_page, "modifie_par": _nom(m.modifie_par), "updated_at": m.updated_at,
            "lignes": [ligne_json(l) for l in m.lignes.all()],
            "signataires": [{"id": s.pk, "fonction": s.fonction, "nom": s.nom, "utilisateur": s.utilisateur_id} for s in m.signataires.all()]}


def releve_json(r):
    s = r.suivi
    v = getattr(s, "validation", None)
    return {"id": r.pk, "statut": r.statut, "statut_libelle": r.get_statut_display(), "fet": s.fiche.numero, "fet_id": s.fiche_id, "service": s.laboratoire.nom,
            "modele": r.modele_id, "verrou": services.verrou(r), "validation": v.get_statut_display() if v else None,
            "signataire_fonction": r.signataire_fonction, "signataire_nom": r.signataire_nom, "conclusion_generale": r.conclusion_generale, "notes": r.notes,
            "reference_criteres": r.reference_criteres, "finalise_par": _nom(r.finalise_par), "finalise_le": r.finalise_le,
            "colonnes": [{"id": c.pk, "ordre": c.ordre, "echantillon": c.echantillon_id, "reference": c.reference, "descriptif": c.descriptif, "localisation": c.localisation,
                          "date_debut_analyse": c.date_debut_analyse, "conclusion": c.conclusion} for c in r.colonnes.all()],
            "lignes": [ligne_json(l) for l in r.lignes.select_related("parametre")],
            "lignes_modele_disponibles": [{"id": lm.pk, "code": lm.code, "libelle": lm.libelle} for lm in r.modele.lignes.exclude(code__in=r.lignes.values_list("code", flat=True))],
            "echantillons_fet": [{"id": e.pk, "code": e.code_echantillon, "designation": e.designation} for e in s.fiche.echantillons.exclude(pk__in=r.colonnes.values_list("echantillon_id", flat=True))],
            "signataires": [{"id": x.pk, "fonction": x.fonction, "nom": x.nom} for x in r.modele.signataires.all()]}


class ReferencesView(APIView):
    permission_classes = [Lecture]

    def get(self, request):
        from labo_referentiels.models import ParametreAnalytique
        from labo_fiches import moteur

        u = request.user
        return Response({"droits": {"modele": user_has_permission(u, "referentiels.manage"), "releve": user_has_permission(u, "essais.manage")},
                         "criteres": [{"code": c, "libelle": l} for c, l in CRITERES], "modes": [{"code": c, "libelle": l} for c, l in MODES],
                         "fonctions": [{"nom": n, "aide": a} for n, (_, a) in moteur.FONCTIONS.items()],
                         "parametres": [{"id": p.pk, "libelle": p.libelle} for p in ParametreAnalytique.objects.filter(actif=True)],
                         "services": [{"id": s.pk, "nom": s.nom, "modele": getattr(s, "modele_rapport", None) and s.modele_rapport.pk} for s in Laboratoire.objects.all()]})


# ---------------------------------------------------------------- Modèles de rapport
class ModelesView(APIView):
    permission_classes = [Lecture]

    def post(self, request):
        _exiger(request.user, "referentiels.manage", "Seul un responsable crée le modèle de rapport d'un service.")
        service = get_object_or_404(Laboratoire, pk=request.data.get("service"))
        m, _ = ModeleRapport.objects.get_or_create(service=service, defaults={"modifie_par": request.user})
        journaliser(request, "CREATE", m)
        return Response(modele_json(m), status=201)


class ModeleView(APIView):
    permission_classes = [Lecture]

    def get(self, request, pk):
        return Response(modele_json(get_object_or_404(ModeleRapport, pk=pk)))

    def patch(self, request, pk):
        _exiger(request.user, "referentiels.manage", "Seul un responsable modifie le modèle de rapport.")
        m = services.maj_modele(get_object_or_404(ModeleRapport, pk=pk), request.user, request.data)
        journaliser(request, "UPDATE", m)
        return Response(modele_json(m))


class LignesModeleView(APIView):
    permission_classes = [Lecture]

    def post(self, request, pk, ligne=None):
        _exiger(request.user, "referentiels.manage", "Seul un responsable modifie le modèle de rapport.")
        m = get_object_or_404(ModeleRapport, pk=pk)
        if ligne == "ordre":
            services.reordonner(m.lignes.all(), request.data.get("ids") or [])
        else:
            services.enregistrer_ligne_modele(m, request.user, request.data)
        return Response(modele_json(m))

    def patch(self, request, pk, ligne):
        _exiger(request.user, "referentiels.manage", "Seul un responsable modifie le modèle de rapport.")
        m = get_object_or_404(ModeleRapport, pk=pk)
        services.enregistrer_ligne_modele(m, request.user, request.data, get_object_or_404(LigneModele, pk=ligne, modele=m))
        return Response(modele_json(m))

    def delete(self, request, pk, ligne):
        _exiger(request.user, "referentiels.manage", "Seul un responsable modifie le modèle de rapport.")
        m = get_object_or_404(ModeleRapport, pk=pk)
        get_object_or_404(LigneModele, pk=ligne, modele=m).delete()
        journaliser(request, "DELETE", m, changements={"ligne": ligne})
        return Response(modele_json(m))


class SignatairesView(APIView):
    permission_classes = [Lecture]

    def post(self, request, pk, sig=None):
        _exiger(request.user, "referentiels.manage", "Seul un responsable modifie les signataires.")
        m = get_object_or_404(ModeleRapport, pk=pk)
        services.enregistrer_signataire(m, request.data, get_object_or_404(Signataire, pk=sig, modele=m) if sig else None)
        return Response(modele_json(m))

    def delete(self, request, pk, sig):
        _exiger(request.user, "referentiels.manage", "Seul un responsable modifie les signataires.")
        m = get_object_or_404(ModeleRapport, pk=pk)
        get_object_or_404(Signataire, pk=sig, modele=m).delete()
        return Response(modele_json(m))


# ---------------------------------------------------------------- Relevés de résultats
class RelevesView(APIView):
    permission_classes = [Lecture]

    def get(self, request):
        """Fiches d'exécution reçues par un service doté d'un modèle de rapport, avec l'état de leur relevé."""
        qs = FETLaboratoire.objects.filter(statut__in=("RECU", "RESULTATS_TRANSMIS"), laboratoire__modele_rapport__isnull=False).select_related(
            "fiche__demande__client__client_profile", "laboratoire").order_by("-date_reception")
        if request.query_params.get("service"):
            qs = qs.filter(laboratoire_id=request.query_params["service"])
        q = (request.query_params.get("q") or "").strip()
        if q:
            qs = qs.filter(fiche__numero__icontains=q) | qs.filter(fiche__echantillons__code_echantillon__icontains=q)
        out = []
        for s in qs.distinct()[:300]:
            r = Releve.objects.filter(suivi=s).first()
            c = s.fiche.demande.client
            out.append({"suivi": s.pk, "fet": s.fiche.numero, "service": s.laboratoire.nom, "date_reception": s.date_reception,
                        "client": getattr(getattr(c, "client_profile", None), "raison_sociale", "") or c.get_full_name() or c.username,
                        "echantillons": [e.code_echantillon for e in s.fiche.echantillons.filter(laboratoires=s.laboratoire)],
                        "releve": r.pk if r else None, "statut": r.get_statut_display() if r else "Non commencé", "statut_code": r.statut if r else None,
                        "validation": s.validation.get_statut_display() if hasattr(s, "validation") else None})
        return Response(out)

    def post(self, request):
        _exiger(request.user, "essais.manage", "Seul le personnel du laboratoire ouvre un relevé de résultats.")
        r = services.creer_releve(get_object_or_404(FETLaboratoire, pk=request.data.get("suivi")), request.user)
        journaliser(request, "CREATE", r)
        return Response(releve_json(r), status=201)


class ReleveView(APIView):
    permission_classes = [Lecture]

    def get(self, request, pk):
        return Response(releve_json(get_object_or_404(Releve, pk=pk)))

    def patch(self, request, pk):
        _exiger(request.user, "essais.manage", "Seul le personnel du laboratoire modifie le relevé.")
        r = services.maj_releve(get_object_or_404(Releve, pk=pk), request.data)
        return Response(releve_json(r))


class CelluleView(APIView):
    permission_classes = [Lecture]

    def post(self, request, pk):
        _exiger(request.user, "essais.manage", "Seul le personnel du laboratoire saisit les résultats.")
        r = get_object_or_404(Releve, pk=pk)
        services.saisir(r, request.user, get_object_or_404(LigneReleve, pk=request.data.get("ligne"), releve=r), get_object_or_404(ColonneReleve, pk=request.data.get("colonne"), releve=r),
                        request.data.get("saisie"), request.data.get("entrees"))
        return Response(releve_json(r))


class LignesReleveView(APIView):
    permission_classes = [Lecture]

    def post(self, request, pk, ligne=None):
        _exiger(request.user, "essais.manage", "Seul le personnel du laboratoire modifie le relevé.")
        r = get_object_or_404(Releve, pk=pk)
        if ligne == "ordre":
            services.reordonner(r.lignes.all(), request.data.get("ids") or [])
        else:
            services.enregistrer_ligne_releve(r, request.user, request.data)
        return Response(releve_json(r))

    def patch(self, request, pk, ligne):
        _exiger(request.user, "essais.manage", "Seul le personnel du laboratoire modifie le relevé.")
        r = get_object_or_404(Releve, pk=pk)
        services.enregistrer_ligne_releve(r, request.user, request.data, get_object_or_404(LigneReleve, pk=ligne, releve=r))
        return Response(releve_json(r))

    def delete(self, request, pk, ligne):
        _exiger(request.user, "essais.manage", "Seul le personnel du laboratoire modifie le relevé.")
        r = get_object_or_404(Releve, pk=pk)
        services.supprimer_ligne_releve(r, get_object_or_404(LigneReleve, pk=ligne, releve=r))
        return Response(releve_json(r))


class ColonnesReleveView(APIView):
    permission_classes = [Lecture]

    def post(self, request, pk, col=None):
        _exiger(request.user, "essais.manage", "Seul le personnel du laboratoire modifie le relevé.")
        r = get_object_or_404(Releve, pk=pk)
        if col == "ordre":
            services.reordonner(r.colonnes.all(), request.data.get("ids") or [])
        else:
            services.enregistrer_colonne(r, request.data)
        return Response(releve_json(r))

    def patch(self, request, pk, col):
        _exiger(request.user, "essais.manage", "Seul le personnel du laboratoire modifie le relevé.")
        r = get_object_or_404(Releve, pk=pk)
        services.enregistrer_colonne(r, request.data, get_object_or_404(ColonneReleve, pk=col, releve=r))
        return Response(releve_json(r))

    def delete(self, request, pk, col):
        _exiger(request.user, "essais.manage", "Seul le personnel du laboratoire modifie le relevé.")
        r = get_object_or_404(Releve, pk=pk)
        services.supprimer_colonne(r, get_object_or_404(ColonneReleve, pk=col, releve=r))
        return Response(releve_json(r))


class ReleveActionView(APIView):
    permission_classes = [Lecture]

    def get(self, request, pk, action):
        if action != "apercu":
            return Response({"detail": "Action inconnue."}, status=404)
        r = get_object_or_404(Releve, pk=pk)
        resp = HttpResponse(pdf.apercu_pdf(r), content_type="application/pdf")
        resp["Content-Disposition"] = f'attachment; filename="Rapport-{r.suivi.fiche.numero.replace("/", "-")}-{r.suivi.laboratoire.code}.pdf"'
        return resp

    def post(self, request, pk, action):
        _exiger(request.user, "essais.manage", "Seul le personnel du laboratoire gère le relevé.")
        r = get_object_or_404(Releve, pk=pk)
        extra = {}
        if action == "reprendre":
            extra["reprises"] = services.reprendre_fiches(r, bool(request.data.get("ecraser")))
        elif action == "finaliser":
            services.finaliser(r, request.user, bool(request.data.get("transcription_verifiee")))
        elif action == "rouvrir":
            services.rouvrir(r, request.user)
        else:
            return Response({"detail": "Action inconnue."}, status=404)
        journaliser(request, "OTHER", r, changements={"action": action})
        r.refresh_from_db()
        return Response({**releve_json(r), **extra})
