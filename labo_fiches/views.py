"""API des lots A4 et A5 (/api/labo/fiches/).

Droits du portail du laboratoire : gabarits referentiels.view / referentiels.manage (conception), referentiels.valider (validation) ;
fiches remplies essais.view / essais.manage (saisie par les techniciens)."""
from django.db.models import Q
from django.http import FileResponse
from django.shortcuts import get_object_or_404
from django.utils import timezone
from rest_framework.exceptions import PermissionDenied, ValidationError
from rest_framework.parsers import FormParser, JSONParser, MultiPartParser
from rest_framework.response import Response
from rest_framework.views import APIView

from clients.permissions_catalog import user_has_permission
from labo_reception.models import AnalyseDemandee
from labo_reception.views import droit
from labo_referentiels.models import ImportFichier, MethodeAnalyse, ModeleFiche, ParametreAnalytique
from laboratoires.models import Laboratoire
from workflow.audit import journaliser

from . import moteur, services
from .models import FicheSaisie, GabaritFiche, PieceFiche, VersionGabarit

Conception, Saisie = droit("referentiels.view", "referentiels.manage"), droit("essais.view", "essais.manage")


def _nom(u):
    return (u.get_full_name() or u.username) if u else None


def _equipements():
    from metrologie.models import Equipement

    jour = timezone.localdate()
    return [{"id": e.pk, "libelle": f"{e.code} - {e.designation}", "statut": e.statut, "statut_libelle": e.get_statut_display(),
             "etalonnage_echu": bool(e.date_prochain_etalonnage and e.date_prochain_etalonnage < jour), "service": e.laboratoire_id} for e in Equipement.objects.order_by("code")[:500]]


def _reactifs():
    from stock.models import Lot

    jour = timezone.localdate()
    return [{"id": l.pk, "libelle": f"{l.article.designation} - lot {l.numero_lot}", "peremption": l.date_peremption, "perime": bool(l.date_peremption and l.date_peremption < jour),
             "restant": l.quantite_restante, "unite": l.unite} for l in Lot.objects.select_related("article").filter(quantite_restante__gt=0).order_by("article__designation", "date_peremption")[:500]]


def version_json(v, detail=False):
    out = {"id": v.pk, "numero": v.numero, "statut": v.statut, "statut_libelle": v.get_statut_display(), "motif": v.motif, "motif_rejet": v.motif_rejet, "redigee_par": _nom(v.redigee_par),
           "redigee_par_id": v.redigee_par_id, "validee_par": _nom(v.validee_par), "validee_le": v.validee_le, "created_at": v.created_at, "nb_champs": len(services.champs(v.structure)),
           "nb_calculs": len([c for c in services.champs(v.structure) if c["type"] == "CALCUL"]), "tests_ok": (v.resultats_tests or {}).get("ok"), "nb_fiches": v.fiches.count()}
    if detail:
        out.update({"structure": v.structure, "jeux_test": v.jeux_test, "resultats_tests": v.resultats_tests, "gabarit": v.gabarit_id, "gabarit_code": v.gabarit.code, "gabarit_titre": v.gabarit.titre})
    return out


def gabarit_json(g, detail=False):
    validee = g.version_validee()
    out = {"id": g.pk, "code": g.code, "titre": g.titre, "categorie": g.categorie, "categorie_libelle": g.get_categorie_display(), "methode": g.methode_id,
           "methode_code": g.methode.code if g.methode_id else None, "service": g.service_id, "service_nom": g.service.nom if g.service_id else None, "modele_source": g.modele_source_id,
           "modele_source_titre": str(g.modele_source) if g.modele_source_id else None, "description": g.description, "actif": g.actif,
           "version_validee": validee.numero if validee else None, "en_cours": [{"id": v.pk, "numero": v.numero, "statut": v.statut} for v in g.versions.all() if v.statut in ("BROUILLON", "EN_VALIDATION")]}
    if detail:
        out["versions"] = [version_json(v) for v in g.versions.all()]
    return out


def fiche_json(f, detail=False):
    v, a = f.version, f.analyse
    nb_err = len([x for x in f.anomalies if x["niveau"] == "ERREUR"])
    out = {"id": f.pk, "numero": f.numero, "statut": f.statut, "statut_libelle": f.get_statut_display(), "gabarit": v.gabarit.titre, "gabarit_code": v.gabarit.code, "version": v.numero,
           "analyse": f.analyse_id, "analyse_libelle": a.libelle if a else None, "echantillon": f.echantillon.code_echantillon if f.echantillon_id else None,
           "designation": f.echantillon.designation if f.echantillon_id else None, "technicien": _nom(f.technicien), "technicien_id": f.technicien_id, "nb_erreurs": nb_err,
           "nb_alertes": len(f.anomalies) - nb_err, "non_conformes": len([c for c in f.conformites.values() if c.get("conforme") is False]), "created_at": f.created_at, "updated_at": f.updated_at,
           "soumise_le": f.soumise_le}
    if detail:
        out.update({"structure": v.structure, "valeurs": f.valeurs, "calculs": f.calculs, "anomalies": f.anomalies, "conformites": f.conformites, "observations": f.observations,
                    "motif_correction": f.motif_correction, "soumise_par": _nom(f.soumise_par), "analyse_statut": a.statut if a else None, "methode": a.methode.code if a and a.methode_id else None,
                    "pieces": [{"id": p.pk, "champ": p.champ, "nom": p.nom_original, "taille": p.taille, "legende": p.legende, "par": _nom(p.ajoute_par), "date": p.created_at,
                                "est_image": p.nom_original.lower().endswith((".jpg", ".jpeg", ".png", ".webp"))} for p in f.pieces.all()],
                    "historique": [{"id": h.pk, "type": h.type_evenement, "type_libelle": h.get_type_evenement_display(), "champ": h.champ, "libelle": h.libelle, "ancienne": h.ancienne,
                                    "nouvelle": h.nouvelle, "motif": h.motif, "auteur": _nom(h.auteur), "date": h.date_heure} for h in f.historique.select_related("auteur")[:300]]})
    return out


def _exiger(user, code, message):
    if not user_has_permission(user, code):
        raise PermissionDenied(message)


# ---------------------------------------------------------------- Références
class ReferencesView(APIView):
    def get(self, request):
        u = request.user
        if not (user_has_permission(u, "referentiels.view") or user_has_permission(u, "essais.view")):
            raise PermissionDenied("Accès réservé au laboratoire.")
        return Response({
            "droits": {"concevoir": user_has_permission(u, "referentiels.manage"), "valider": user_has_permission(u, "referentiels.valider"), "saisir": user_has_permission(u, "essais.manage")},
            "utilisateur": u.pk, "types_champs": [{"code": c, "libelle": l} for c, l in services.TYPES_CHAMPS.items()],
            "categories": [{"code": c, "libelle": l} for c, l in ModeleFiche.CATEGORIES],
            "fonctions": [{"nom": n, "aide": a} for n, (_, a) in moteur.FONCTIONS.items()],
            "methodes": [{"id": m.pk, "code": m.code, "intitule": m.intitule} for m in MethodeAnalyse.objects.filter(actif=True)],
            "services": [{"id": s.pk, "nom": s.nom} for s in Laboratoire.objects.all()],
            "modeles": [{"id": m.pk, "libelle": f"{m.code} - {m.titre} ({m.type_document})"} for m in ModeleFiche.objects.filter(actif=True)],
            "parametres": [{"code": p.code, "libelle": p.libelle, "unite": p.unite_defaut.symbole if p.unite_defaut_id else ""} for p in ParametreAnalytique.objects.filter(actif=True).select_related("unite_defaut")],
            "equipements": _equipements(), "reactifs": _reactifs(),
        })


# ---------------------------------------------------------------- Formules (A5)
class VerifierFormuleView(APIView):
    """Vérifie une formule et, si des valeurs sont fournies, calcule le résultat (aucune donnée enregistrée)."""
    permission_classes = [Conception]

    def post(self, request):
        formule, valeurs = request.data.get("formule"), request.data.get("valeurs") or {}
        try:
            refs = sorted(moteur.references(formule))
        except moteur.ErreurFormule as e:
            return Response({"valide": False, "erreur": str(e)})
        out = {"valide": True, "references": refs}
        if valeurs:
            try:
                out["resultat"] = moteur.formater(moteur.evaluer(formule, valeurs))
            except (moteur.ErreurCalcul, moteur.ErreurFormule) as e:
                out["erreur_calcul"] = str(e)
        return Response(out)


class TraduireFormuleView(APIView):
    permission_classes = [Conception]

    def post(self, request):
        return Response(moteur.traduire_excel(request.data.get("formule") or ""))


class FormulesImportView(APIView):
    """Formules relevées dans un ancien classeur Excel (import ou modèle du lot A1), avec la traduction proposée à relire."""
    permission_classes = [Conception]

    def get(self, request):
        p = request.query_params
        if p.get("import"):
            analyse = get_object_or_404(ImportFichier, pk=p["import"]).analyse
        elif p.get("modele"):
            m = get_object_or_404(ModeleFiche, pk=p["modele"])
            v = m.versions.order_by("-numero").first()
            analyse = v.analyse if v else {}
        else:
            raise ValidationError({"detail": "Indiquez un import ou un modèle."})
        return Response(services.formules_a_traduire(analyse))


# ---------------------------------------------------------------- Gabarits et versions (A4)
class GabaritsView(APIView):
    permission_classes = [Conception]

    def get(self, request):
        p = request.query_params
        qs = GabaritFiche.objects.select_related("methode", "service", "modele_source").prefetch_related("versions")
        if p.get("q"):
            qs = qs.filter(Q(code__icontains=p["q"]) | Q(titre__icontains=p["q"]))
        if p.get("categorie"):
            qs = qs.filter(categorie=p["categorie"])
        if p.get("methode"):
            qs = qs.filter(methode_id=p["methode"])
        return Response([gabarit_json(g) for g in qs])

    def post(self, request):
        g = services.creer_gabarit(request.data, request.user)
        journaliser(request, "CREATE", g)
        return Response(gabarit_json(g, True), status=201)


class GabaritView(APIView):
    permission_classes = [Conception]

    def get(self, request, pk):
        return Response(gabarit_json(get_object_or_404(GabaritFiche, pk=pk), True))

    def patch(self, request, pk):
        g = get_object_or_404(GabaritFiche, pk=pk)
        for champ in ("titre", "categorie", "description", "actif"):
            if champ in request.data:
                setattr(g, champ, request.data[champ])
        for champ in ("methode", "service", "modele_source"):
            if champ in request.data:
                setattr(g, f"{champ}_id", request.data[champ] or None)
        g.save()
        journaliser(request, "UPDATE", g)
        return Response(gabarit_json(g, True))


class NouvelleVersionView(APIView):
    permission_classes = [Conception]

    def post(self, request, pk):
        v = services.nouvelle_version(get_object_or_404(GabaritFiche, pk=pk), request.user, request.data.get("motif", ""))
        journaliser(request, "CREATE", v)
        return Response(version_json(v, True), status=201)


class VersionView(APIView):
    permission_classes = [Conception]

    def get(self, request, pk):
        return Response(version_json(get_object_or_404(VersionGabarit, pk=pk), True))

    def patch(self, request, pk):
        v = services.modifier_version(get_object_or_404(VersionGabarit, pk=pk), request.user, request.data)
        journaliser(request, "UPDATE", v)
        return Response(version_json(v, True))


class VersionActionView(APIView):
    permission_classes = [Conception]

    def post(self, request, pk, action):
        v = get_object_or_404(VersionGabarit, pk=pk)
        if action == "tester":
            services.tester_version(v)
        elif action == "soumettre":
            services.soumettre_version(v, request.user)
        elif action == "valider":
            _exiger(request.user, "referentiels.valider", "Seul un responsable habilité peut valider une fiche technique.")
            services.valider_version(v, request.user)
        elif action == "rejeter":
            _exiger(request.user, "referentiels.valider", "Seul un responsable habilité peut renvoyer une fiche technique.")
            services.rejeter_version(v, request.user, request.data.get("motif"))
        elif action == "apercu":
            return Response(services.calculer(v.structure, request.data.get("valeurs") or {}))
        else:
            return Response({"detail": "Action inconnue."}, status=404)
        journaliser(request, "OTHER", v, changements={"action": action})
        return Response(version_json(v, True))


# ---------------------------------------------------------------- Fiches remplies
class FichesView(APIView):
    permission_classes = [Saisie]

    def get(self, request):
        p, u = request.query_params, request.user
        qs = FicheSaisie.objects.select_related("version__gabarit", "analyse", "echantillon", "technicien")
        if p.get("analyse"):
            qs = qs.filter(analyse_id=p["analyse"])
        if p.get("statut"):
            qs = qs.filter(statut=p["statut"])
        if p.get("mes") == "1":
            qs = qs.filter(technicien=u)
        if p.get("q"):
            qs = qs.filter(Q(numero__icontains=p["q"]) | Q(echantillon__code_echantillon__icontains=p["q"]) | Q(version__gabarit__titre__icontains=p["q"]))
        return Response([fiche_json(f) for f in qs[:300]])

    def post(self, request):
        gabarit = get_object_or_404(GabaritFiche, pk=request.data.get("gabarit"))
        analyse = get_object_or_404(AnalyseDemandee, pk=request.data["analyse"]) if request.data.get("analyse") else None
        f = services.creer_fiche(request.user, gabarit, analyse)
        journaliser(request, "CREATE", f)
        return Response(fiche_json(f, True), status=201)


class FicheView(APIView):
    permission_classes = [Saisie]

    def get(self, request, pk):
        return Response(fiche_json(get_object_or_404(FicheSaisie, pk=pk), True))

    def patch(self, request, pk):
        f = services.enregistrer(get_object_or_404(FicheSaisie, pk=pk), request.user, request.data.get("valeurs"), request.data.get("observations"))
        return Response(fiche_json(f, True))


class FicheActionView(APIView):
    permission_classes = [Saisie]

    def post(self, request, pk, action):
        f = get_object_or_404(FicheSaisie, pk=pk)
        if action == "calculer":  # aperçu des calculs pendant la saisie, sans enregistrer
            valeurs = {**f.valeurs, **(request.data.get("valeurs") or {})}
            nb = {}
            for p in f.pieces.all():
                nb[p.champ] = nb.get(p.champ, 0) + 1
            return Response(services.calculer(f.version.structure, valeurs, services.contexte_fiche(f), nb))
        if action == "soumettre":
            services.soumettre(f, request.user, bool(request.data.get("terminer_analyse")))
        elif action == "reouvrir":
            services.reouvrir(f, request.user, request.data.get("motif"))
        elif action == "annuler":
            services.annuler(f, request.user, request.data.get("motif"))
        else:
            return Response({"detail": "Action inconnue."}, status=404)
        journaliser(request, "OTHER", f, changements={"action": action})
        return Response(fiche_json(f, True))


class PiecesFicheView(APIView):
    permission_classes = [Saisie]
    parser_classes = [MultiPartParser, FormParser, JSONParser]

    def post(self, request, pk):
        f = get_object_or_404(FicheSaisie, pk=pk)
        if "fichier" not in request.FILES:
            raise ValidationError({"fichier": "Fichier obligatoire."})
        services.ajouter_piece(f, request.FILES["fichier"], request.user, request.data.get("champ", ""), request.data.get("legende", ""))
        return Response(fiche_json(f, True), status=201)


class PieceFicheView(APIView):
    permission_classes = [Saisie]

    def get(self, request, pk, piece):
        p = get_object_or_404(PieceFiche, pk=piece, fiche_id=pk)
        return FileResponse(p.fichier.open("rb"), as_attachment=False, filename=p.nom_original)

    def delete(self, request, pk, piece):
        p = get_object_or_404(PieceFiche, pk=piece, fiche_id=pk)
        f = p.fiche
        services.supprimer_piece(p, request.user)
        return Response(fiche_json(f, True))


class GabaritsAnalyseView(APIView):
    """Gabarits utilisables pour une analyse (même méthode, même service ou génériques) et fiches déjà ouvertes."""
    permission_classes = [Saisie]

    def get(self, request, pk):
        a = get_object_or_404(AnalyseDemandee, pk=pk)
        qs = GabaritFiche.objects.filter(actif=True, versions__statut="VALIDEE").distinct().select_related("methode", "service", "modele_source").prefetch_related("versions")
        if a.methode_id:
            qs = qs.filter(Q(methode_id=a.methode_id) | Q(methode__isnull=True))
        else:
            qs = qs.filter(methode__isnull=True)
        if a.service_id:
            qs = qs.filter(Q(service_id=a.service_id) | Q(service__isnull=True) | Q(methode_id=a.methode_id))
        gabarits = sorted(qs, key=lambda g: (g.methode_id is None, g.code))
        return Response({"gabarits": [gabarit_json(g) for g in gabarits],
                         "fiches": [fiche_json(f) for f in a.fiches.select_related("version__gabarit", "echantillon", "technicien").exclude(statut="ANNULEE")]})
