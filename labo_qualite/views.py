"""API des lots A6 et A7 (/api/labo/qualite/).

Droits du portail du laboratoire : consultation essais.view ; contrôles et déclaration de non-conformité essais.manage ;
critères referentiels.manage (saisie) et referentiels.valider (validation) ; traitement et clôture des non-conformités qualite.manage ;
traitement des alertes de stock stock.manage."""
from django.contrib.auth.models import User
from django.db.models import Count, Q, Sum
from django.shortcuts import get_object_or_404
from django.utils import timezone
from rest_framework.exceptions import PermissionDenied
from rest_framework.response import Response
from rest_framework.views import APIView

from clients.permissions_catalog import user_has_permission
from labo_reception.models import AnalyseDemandee
from labo_reception.views import droit
from labo_referentiels.models import MethodeAnalyse, ParametreAnalytique
from laboratoires.models import Laboratoire
from metrologie.models import Equipement
from qualite.models import ActionQualite
from stock.models import Alerte, Lot
from workflow.audit import journaliser

from . import controle, moyens
from .models import ControleQualite, CritereControle, SuiviNonConformite, UtilisationMoyen

Lecture = droit("essais.view", "essais.manage")


def _nom(u):
    return (u.get_full_name() or u.username) if u else None


def _f(d):
    return None if d is None else format(d.normalize(), "f")


def _exiger(user, code, message):
    if not user_has_permission(user, code):
        raise PermissionDenied(message)


def utilisation_json(u):
    return {"id": u.pk, "type": u.type_moyen, "date": u.date_heure, "fiche": u.fiche.numero, "fiche_id": u.fiche_id, "analyse": u.analyse.libelle if u.analyse_id else None,
            "echantillon": u.fiche.echantillon.code_echantillon if u.fiche.echantillon_id else None, "technicien": _nom(u.technicien), "etat": u.etat, "annulee": u.annulee,
            "equipement": f"{u.equipement.code} - {u.equipement.designation}" if u.equipement_id else None,
            "lot": f"{u.lot.article.designation} - lot {u.lot.numero_lot}" if u.lot_id else None, "quantite": _f(u.quantite), "unite": u.unite,
            "sortie": u.sortie.numero_sortie if u.sortie_id else None}


def equipement_json(e, jour):
    bloq, alertes = moyens.etat_equipement(e, jour)
    return {"id": e.pk, "code": e.code, "designation": e.designation, "type": e.get_type_display(), "statut": e.statut, "statut_libelle": e.get_statut_display(),
            "service": e.laboratoire.nom if e.laboratoire_id else None, "service_id": e.laboratoire_id, "localisation": e.localisation, "dernier_etalonnage": e.date_dernier_etalonnage,
            "prochain_etalonnage": e.date_prochain_etalonnage, "bloquants": bloq, "alertes": alertes, "utilisable": not bloq, "nb_utilisations": getattr(e, "nb_util", None)}


def lot_json(l, jour):
    bloq, alertes = moyens.etat_lot(l, jour)
    return {"id": l.pk, "article": l.article.designation, "reference": l.article.reference_interne, "numero_lot": l.numero_lot, "restant": l.quantite_restante, "unite": l.unite,
            "peremption": l.date_peremption, "ouvert": l.ouvert, "critique": l.article.est_critique, "stock_article": l.article.quantite_stock, "seuil": l.article.seuil_alerte,
            "sous_seuil": l.article.quantite_stock <= l.article.seuil_alerte, "bloquants": bloq, "alertes": alertes, "utilisable": not bloq,
            "consomme": getattr(l, "consomme", None)}


def critere_json(c):
    return {"id": c.pk, "code": c.code, "libelle": c.libelle, "type_controle": c.type_controle, "type_libelle": c.get_type_controle_display(), "methode": c.methode_id, "methode_code": c.methode.code,
            "parametre": c.parametre_id, "parametre_libelle": c.parametre.libelle if c.parametre_id else None, "service": c.service_id, "service_nom": c.service.nom if c.service_id else None,
            "unite": c.unite, "valeur_cible": _f(c.valeur_cible), "tolerance": _f(c.tolerance), "tolerance_relative": c.tolerance_relative, "valeur_min": _f(c.valeur_min),
            "valeur_max": _f(c.valeur_max), "z_max": _f(c.z_max), "nb_mesures_min": c.nb_mesures_min, "regle_tendance": c.regle_tendance, "obligatoire_par_serie": c.obligatoire_par_serie,
            "frequence": c.frequence, "statut": c.statut, "statut_libelle": c.get_statut_display(), "saisi_par": _nom(c.saisi_par), "saisi_par_id": c.saisi_par_id,
            "valide_par": _nom(c.valide_par), "valide_le": c.valide_le}


def controle_json(x):
    nc = x.non_conformite
    suivi = getattr(nc, "suivi_labo", None) if nc else None
    return {"id": x.pk, "numero": x.numero, "date": x.date_controle, "critere": x.critere_id, "critere_libelle": x.critere.libelle, "type": x.critere.type_controle,
            "type_libelle": x.critere.get_type_controle_display(), "methode": x.critere.methode.code, "service": x.service.nom if x.service_id else None, "technicien": _nom(x.technicien),
            "equipement": x.equipement.code if x.equipement_id else None, "valeurs": x.valeurs, "valeur_retenue": _f(x.valeur_retenue), "ecart": _f(x.ecart), "z_score": _f(x.z_score),
            "resultat": x.resultat, "detail": x.detail, "anomalies": x.anomalies, "organisme": x.organisme, "reference_externe": x.reference_externe, "operateurs": x.operateurs,
            "commentaire": x.commentaire, "analyses": [f"{a.libelle} ({a.echantillon.code_echantillon})" for a in x.analyses.all()],
            "non_conformite": nc.numero if nc else None, "nc_suivi": suivi.pk if suivi else None, "nc_statut": suivi.statut if suivi else None}


def nc_json(s, detail=False):
    nc = s.non_conformite
    actions = list(nc.actions.all())
    out = {"id": s.pk, "numero": nc.numero, "date": nc.date_creation, "gravite": nc.gravite, "gravite_libelle": nc.get_gravite_display(), "description": nc.description,
           "origine": s.origine, "origine_libelle": s.get_origine_display(), "statut": s.statut, "statut_libelle": s.get_statut_display(), "service": s.service.nom if s.service_id else None,
           "responsable": _nom(nc.responsable), "responsable_id": nc.responsable_id, "nb_actions": len(actions), "actions_ouvertes": len([a for a in actions if a.statut != "CLOTUREE"]),
           "essai": nc.essai.numero if nc.essai_id else None}
    if detail:
        out.update({"analyse_causes": s.analyse_causes, "impact": s.impact, "commentaire_cloture": s.commentaire_cloture, "efficacite_verifiee": s.efficacite_verifiee,
                    "ouverte_par": _nom(s.ouverte_par), "cloturee_par": _nom(s.cloturee_par), "cloturee_le": s.cloturee_le,
                    "actions": [{"id": a.pk, "type": a.type, "type_libelle": a.get_type_display(), "description": a.description, "responsable": _nom(a.responsable), "statut": a.statut,
                                 "statut_libelle": a.get_statut_display(), "date": a.date_planification, "date_cloture": a.date_cloture} for a in actions],
                    "controles": [{"numero": c.numero, "detail": c.detail, "date": c.date_controle} for c in nc.controles_qualite.all()]})
    return out


class ReferencesView(APIView):
    permission_classes = [Lecture]

    def get(self, request):
        u = request.user
        return Response({
            "droits": {"controler": user_has_permission(u, "essais.manage"), "criteres": user_has_permission(u, "referentiels.manage"), "valider": user_has_permission(u, "referentiels.valider"),
                       "traiter_nc": user_has_permission(u, "qualite.manage"), "stock": user_has_permission(u, "stock.manage")},
            "utilisateur": u.pk, "types": [{"code": c, "libelle": l} for c, l in CritereControle.TYPES], "gravites": [{"code": "MINEURE", "libelle": "Mineure"}, {"code": "MAJEURE", "libelle": "Majeure"}, {"code": "CRITIQUE", "libelle": "Critique"}],
            "origines": [{"code": c, "libelle": l} for c, l in SuiviNonConformite.ORIGINES],
            "methodes": [{"id": m.pk, "code": m.code, "intitule": m.intitule} for m in MethodeAnalyse.objects.filter(actif=True)],
            "parametres": [{"id": p.pk, "libelle": p.libelle} for p in ParametreAnalytique.objects.filter(actif=True)],
            "services": [{"id": s.pk, "nom": s.nom} for s in Laboratoire.objects.all()],
            "equipements": [{"id": e.pk, "libelle": f"{e.code} - {e.designation}"} for e in Equipement.objects.order_by("code")[:500]],
            "analyses_en_cours": [{"id": a.pk, "libelle": f"{a.libelle} ({a.echantillon.code_echantillon})", "methode": a.methode_id} for a in
                                  AnalyseDemandee.objects.filter(statut__in=("PROGRAMMEE", "EN_COURS")).select_related("echantillon").order_by("-id")[:300]],
            "responsables": [{"id": x.pk, "nom": _nom(x)} for x in User.objects.filter(client_profile__role__in=("GESTIONNAIRE", "ADMIN", "TECHNICIEN"), is_active=True).order_by("first_name")],
        })


# ---------------------------------------------------------------- Lot A6
class EquipementsView(APIView):
    permission_classes = [Lecture]

    def get(self, request):
        jour = timezone.localdate()
        qs = Equipement.objects.select_related("laboratoire").prefetch_related("pannes", "maintenances_preventives").annotate(nb_util=Count("utilisations_analyses", filter=Q(utilisations_analyses__annulee=False)))
        if request.query_params.get("service"):
            qs = qs.filter(laboratoire_id=request.query_params["service"])
        lignes = [equipement_json(e, jour) for e in qs.order_by("code")]
        if request.query_params.get("etat") == "bloques":
            lignes = [x for x in lignes if not x["utilisable"]]
        return Response(lignes)


class EquipementView(APIView):
    permission_classes = [Lecture]

    def get(self, request, pk):
        e = get_object_or_404(Equipement, pk=pk)
        out = equipement_json(e, timezone.localdate())
        out.update({"utilisations": [utilisation_json(u) for u in e.utilisations_analyses.select_related("fiche__echantillon", "analyse", "technicien")[:200]],
                    "etalonnages": [{"date": x.date_etalonnage, "prochain": x.date_prochain, "prestataire": x.prestataire, "resultat": x.resultat} for x in e.etalonnages.order_by("-date_etalonnage")[:20]],
                    "pannes": [{"date": x.date_panne, "reparation": x.date_reparation, "description": x.description} for x in e.pannes.order_by("-date_panne")[:20]],
                    "maintenances": [{"prevue": x.date_prevue, "realisee": x.date_realisee, "statut": x.get_statut_display()} for x in e.maintenances_preventives.order_by("-date_prevue")[:20]],
                    "controles": [{"numero": c.numero, "date": c.date_controle, "critere": c.critere.libelle, "resultat": c.resultat} for c in e.controles_qualite.select_related("critere")[:20]]})
        return Response(out)


class LotsView(APIView):
    permission_classes = [Lecture]

    def get(self, request):
        jour = timezone.localdate()
        qs = Lot.objects.select_related("article").prefetch_related("quarantaines").annotate(consomme=Sum("utilisations_analyses__quantite", filter=Q(utilisations_analyses__annulee=False)))
        if request.query_params.get("tous") != "1":
            qs = qs.filter(quantite_restante__gt=0)
        lignes = [lot_json(l, jour) for l in qs.order_by("date_peremption", "article__designation")[:500]]
        for x in lignes:
            x["consomme"] = _f(x["consomme"]) if x["consomme"] is not None else None
        return Response(lignes)


class LotView(APIView):
    permission_classes = [Lecture]

    def get(self, request, pk):
        l = get_object_or_404(Lot.objects.select_related("article"), pk=pk)
        out = lot_json(l, timezone.localdate())
        out["utilisations"] = [utilisation_json(u) for u in l.utilisations_analyses.select_related("fiche__echantillon", "analyse", "technicien", "sortie")[:200]]
        out["mouvements"] = [{"date": m.date_mouvement, "type": m.get_type_mouvement_display(), "quantite": m.quantite, "apres": m.quantite_apres, "reference": m.reference_document,
                              "description": m.description, "par": _nom(m.utilisateur)} for m in l.mouvements.select_related("utilisateur")[:100]]
        return Response(out)


class AlertesStockView(APIView):
    permission_classes = [Lecture]

    def get(self, request):
        qs = Alerte.objects.filter(traitee=False).order_by("-date_creation")[:200]
        return Response([{"id": a.pk, "titre": a.titre, "message": a.message, "type": a.type_alerte, "type_libelle": a.get_type_alerte_display(), "niveau": a.niveau_priorite,
                          "date": a.date_creation} for a in qs])

    def post(self, request):
        _exiger(request.user, "stock.manage", "Seul le gestionnaire du stock peut traiter une alerte.")
        a = get_object_or_404(Alerte, pk=request.data.get("id"), traitee=False)
        a.traitee, a.traite_par, a.date_traitement, a.commentaire = True, request.user, timezone.now(), request.data.get("commentaire") or ""
        a.save()
        return Response({"ok": True})


# ---------------------------------------------------------------- Lot A7
class CriteresView(APIView):
    permission_classes = [Lecture]

    def get(self, request):
        qs = CritereControle.objects.select_related("methode", "parametre", "service", "saisi_par", "valide_par")
        p = request.query_params
        if p.get("statut"):
            qs = qs.filter(statut=p["statut"])
        if p.get("methode"):
            qs = qs.filter(methode_id=p["methode"])
        return Response([critere_json(c) for c in qs])

    def post(self, request):
        _exiger(request.user, "referentiels.manage", "Seul un responsable peut définir les critères d'acceptation.")
        c = controle.creer_critere(request.user, request.data)
        journaliser(request, "CREATE", c)
        return Response(critere_json(c), status=201)


class CritereView(APIView):
    permission_classes = [Lecture]

    def get(self, request, pk):
        c = get_object_or_404(CritereControle, pk=pk)
        return Response({**critere_json(c), "carte": controle.carte(c)})

    def patch(self, request, pk):
        _exiger(request.user, "referentiels.manage", "Seul un responsable peut modifier les critères d'acceptation.")
        c = controle.modifier_critere(get_object_or_404(CritereControle, pk=pk), request.user, request.data)
        journaliser(request, "UPDATE", c)
        return Response(critere_json(c))


class CritereActionView(APIView):
    permission_classes = [Lecture]

    def post(self, request, pk, action):
        c = get_object_or_404(CritereControle, pk=pk)
        _exiger(request.user, "referentiels.valider", "Seul un responsable habilité peut valider ou retirer un critère.")
        if action == "valider":
            controle.valider_critere(c, request.user)
        elif action == "retirer":
            controle.retirer_critere(c, request.user)
        else:
            return Response({"detail": "Action inconnue."}, status=404)
        journaliser(request, "OTHER", c, changements={"action": action})
        return Response(critere_json(c))


class ControlesView(APIView):
    permission_classes = [Lecture]

    def get(self, request):
        qs = ControleQualite.objects.select_related("critere__methode", "service", "technicien", "equipement", "non_conformite__suivi_labo").prefetch_related("analyses__echantillon")
        p = request.query_params
        if p.get("resultat"):
            qs = qs.filter(resultat=p["resultat"])
        if p.get("critere"):
            qs = qs.filter(critere_id=p["critere"])
        if p.get("type"):
            qs = qs.filter(critere__type_controle=p["type"])
        return Response([controle_json(x) for x in qs[:300]])

    def post(self, request):
        critere = get_object_or_404(CritereControle, pk=request.data.get("critere"))
        x = controle.enregistrer_controle(request.user, critere, request.data)
        journaliser(request, "CREATE", x)
        return Response(controle_json(x), status=201)


class EvaluerView(APIView):
    """Aperçu du résultat d'un contrôle avant enregistrement."""
    permission_classes = [Lecture]

    def post(self, request):
        c = get_object_or_404(CritereControle, pk=request.data.get("critere"))
        r = controle.evaluer(c, [str(v) for v in (request.data.get("valeurs") or []) if str(v).strip()], request.data.get("z_score"))
        return Response({"conforme": r["conforme"], "detail": r["detail"], "valeur_retenue": _f(r["valeur_retenue"]) if r["valeur_retenue"] is not None else None})


class NonConformitesView(APIView):
    permission_classes = [Lecture]

    def get(self, request):
        qs = SuiviNonConformite.objects.select_related("non_conformite__responsable", "non_conformite__essai", "service").prefetch_related("non_conformite__actions")
        if request.query_params.get("statut"):
            qs = qs.filter(statut=request.query_params["statut"])
        return Response([nc_json(s) for s in qs[:300]])

    def post(self, request):
        if not (user_has_permission(request.user, "essais.manage") or user_has_permission(request.user, "qualite.manage")):
            raise PermissionDenied("Accès refusé.")
        d = request.data
        if not (d.get("description") or "").strip():
            return Response({"description": "Décrivez la non-conformité."}, status=400)
        s = controle.ouvrir_nc(request.user, d["description"].strip(), d.get("origine") or "AUTRE", d.get("gravite") or "MINEURE", Laboratoire.objects.filter(pk=d.get("service") or 0).first())
        journaliser(request, "CREATE", s.non_conformite)
        return Response(nc_json(s, True), status=201)


class NonConformiteView(APIView):
    permission_classes = [Lecture]

    def get(self, request, pk):
        return Response(nc_json(get_object_or_404(SuiviNonConformite, pk=pk), True))

    def patch(self, request, pk):
        _exiger(request.user, "qualite.manage", "Seul le responsable qualité traite les non-conformités.")
        s = controle.traiter_nc(get_object_or_404(SuiviNonConformite, pk=pk), request.user, request.data)
        journaliser(request, "UPDATE", s.non_conformite)
        return Response(nc_json(s, True))


class NonConformiteActionView(APIView):
    permission_classes = [Lecture]

    def post(self, request, pk, action):
        _exiger(request.user, "qualite.manage", "Seul le responsable qualité traite les non-conformités.")
        s = get_object_or_404(SuiviNonConformite, pk=pk)
        if action == "action":
            controle.ajouter_action(s, request.user, request.data)
        elif action == "cloturer-action":
            controle.cloturer_action(get_object_or_404(ActionQualite, pk=request.data.get("id"), non_conformite=s.non_conformite), request.user)
        elif action == "cloturer":
            controle.cloturer_nc(s, request.user, request.data.get("commentaire"), bool(request.data.get("efficacite_verifiee")))
        else:
            return Response({"detail": "Action inconnue."}, status=404)
        journaliser(request, "OTHER", s.non_conformite, changements={"action": action})
        return Response(nc_json(s, True))


class SyntheseView(APIView):
    """Chiffres clés des moyens et de la qualité (alimente les tableaux de bord du lot A10)."""
    permission_classes = [Lecture]

    def get(self, request):
        jour = timezone.localdate()
        eqs = [equipement_json(e, jour) for e in Equipement.objects.prefetch_related("pannes", "maintenances_preventives")]
        lots = [lot_json(l, jour) for l in Lot.objects.filter(quantite_restante__gt=0).select_related("article").prefetch_related("quarantaines")]
        ctl = ControleQualite.objects.filter(date_controle__gte=jour.replace(day=1))
        return Response({"equipements": len(eqs), "equipements_bloques": len([e for e in eqs if not e["utilisable"]]), "lots_bloques": len([l for l in lots if not l["utilisable"]]),
                         "lots_alerte": len([l for l in lots if l["alertes"] or l["sous_seuil"]]), "alertes_stock": Alerte.objects.filter(traitee=False).count(),
                         "controles_mois": ctl.count(), "controles_non_conformes_mois": ctl.filter(resultat="NON_CONFORME").count(),
                         "nc_ouvertes": SuiviNonConformite.objects.exclude(statut="CLOTUREE").count(),
                         "utilisations_mois": UtilisationMoyen.objects.filter(annulee=False, date_heure__date__gte=jour.replace(day=1)).count()})
