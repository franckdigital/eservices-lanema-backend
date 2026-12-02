"""Lot A7 : critères d'acceptation, contrôles qualité analytiques, détection d'anomalies et traitement des non-conformités."""
from decimal import Decimal, InvalidOperation

from django.db import transaction
from django.db.models import Q
from django.utils import timezone
from rest_framework.exceptions import ValidationError

from notifications.models import notifier_admins, notifier_utilisateurs_par_role
from qualite.models import ActionQualite, CompteurSequence, NonConformite

from .models import ControleQualite, CritereControle, SuiviNonConformite

CHAMPS_CRITERE = ("libelle", "type_controle", "methode_id", "parametre_id", "service_id", "unite", "valeur_cible", "tolerance", "tolerance_relative", "valeur_min", "valeur_max",
                  "z_max", "nb_mesures_min", "regle_tendance", "obligatoire_par_serie", "frequence")
DECIMAUX = ("valeur_cible", "tolerance", "valeur_min", "valeur_max", "z_max")


def _err(message, champ="detail"):
    return ValidationError({champ: message})


def _dec(v, champ=None):
    if v in (None, ""):
        return None
    try:
        d = Decimal(str(v).replace(",", ".").replace(" ", ""))
    except InvalidOperation:
        raise _err("Valeur numérique attendue.", champ or "detail")
    if not d.is_finite():
        raise _err("Valeur numérique attendue.", champ or "detail")
    return d


def _fmt(d):
    return None if d is None else format(Decimal(d).normalize(), "f")


# ---------------------------------------------------------------- Critères d'acceptation
def controler_critere(c):
    t = c.type_controle
    if t == "BLANC" and c.valeur_max is None:
        raise _err("Un blanc exige la valeur maximale admise.", "valeur_max")
    if t in ("TEMOIN", "CONTROLE_INTERNE") and not ((c.valeur_cible is not None and c.tolerance is not None) or c.valeur_min is not None or c.valeur_max is not None):
        raise _err("Indiquez la valeur cible et la tolérance, ou une plage admise.", "tolerance")
    if t in ("REPETABILITE", "REPRODUCTIBILITE"):
        if c.tolerance is None:
            raise _err("Indiquez l'écart maximal admis entre les mesures.", "tolerance")
        if c.nb_mesures_min < 2:
            c.nb_mesures_min = 2
    if t == "EIL" and c.z_max is None:
        raise _err("Indiquez le |z| maximal admis.", "z_max")
    if c.tolerance is not None and c.tolerance < 0:
        raise _err("La tolérance doit être positive.", "tolerance")
    if c.valeur_min is not None and c.valeur_max is not None and c.valeur_min > c.valeur_max:
        raise _err("Le minimum dépasse le maximum.", "valeur_min")
    if c.regle_tendance is not None and c.regle_tendance < 2:
        raise _err("La règle de tendance porte sur au moins 2 contrôles.", "regle_tendance")
    if c.regle_tendance and c.valeur_cible is None:
        raise _err("La règle de tendance exige une valeur cible.", "regle_tendance")


def _appliquer(c, data):
    for champ in CHAMPS_CRITERE:
        cle = champ[:-3] if champ.endswith("_id") else champ
        if cle in data:
            v = data[cle]
            if champ in DECIMAUX:
                v = _dec(v, cle)
            elif champ.endswith("_id"):
                v = v or None
            elif champ in ("nb_mesures_min", "regle_tendance"):
                v = int(v) if v not in (None, "") else (1 if champ == "nb_mesures_min" else None)
            elif champ in ("tolerance_relative", "obligatoire_par_serie"):
                v = bool(v)
            setattr(c, champ, v)


@transaction.atomic
def creer_critere(user, data):
    code = str(data.get("code") or "").strip().upper()
    if not code or not data.get("libelle") or not data.get("methode") or data.get("type_controle") not in dict(CritereControle.TYPES):
        raise _err("Code, libellé, méthode et type de contrôle obligatoires.")
    if CritereControle.objects.filter(code=code).exists():
        raise _err("Ce code est déjà utilisé.", "code")
    c = CritereControle(code=code, saisi_par=user)
    _appliquer(c, data)
    controler_critere(c)
    c.save()
    return c


def modifier_critere(c, user, data):
    if c.statut != "BROUILLON":
        raise _err("Un critère validé n'est plus modifiable : retirez-le et créez-en un nouveau.")
    _appliquer(c, data)
    controler_critere(c)
    c.save()
    return c


def valider_critere(c, user):
    if c.statut != "BROUILLON":
        raise _err("Seul un critère en brouillon peut être validé.")
    if c.saisi_par_id == user.pk:
        raise _err("La validation est faite par une autre personne que celle qui a saisi le critère.")
    controler_critere(c)
    c.statut, c.valide_par, c.valide_le = "VALIDE", user, timezone.now()
    c.save()
    return c


def retirer_critere(c, user):
    if c.statut != "VALIDE":
        raise _err("Seul un critère validé peut être retiré.")
    c.statut = "RETIRE"
    c.save(update_fields=["statut"])
    return c


# ---------------------------------------------------------------- Évaluation d'un contrôle
def evaluer(c, valeurs, z_score=None):
    """Applique le critère aux mesures. Renvoie {valeur_retenue, ecart, z_score, conforme, detail}."""
    vals = [_dec(v, "valeurs") for v in valeurs if v not in (None, "")]
    if c.type_controle == "EIL" and z_score not in (None, ""):
        z = _dec(z_score, "z_score")
        moyenne = (sum(vals) / len(vals)) if vals else None
    else:
        if len(vals) < max(1, c.nb_mesures_min):
            raise _err(f"Ce contrôle exige au moins {max(1, c.nb_mesures_min)} mesure(s).", "valeurs")
        moyenne, z = sum(vals) / len(vals), None
    u = f" {c.unite}" if c.unite else ""
    t = c.type_controle
    if t == "BLANC":
        return {"valeur_retenue": moyenne, "ecart": None, "z_score": None, "conforme": moyenne <= c.valeur_max, "detail": f"Blanc {_fmt(moyenne)}{u} ; maximum admis {_fmt(c.valeur_max)}{u}"}
    if t in ("TEMOIN", "CONTROLE_INTERNE"):
        if c.valeur_cible is not None and c.tolerance is not None:
            ecart = moyenne - c.valeur_cible
            if c.tolerance_relative:
                if c.valeur_cible == 0:
                    raise _err("Tolérance relative impossible avec une cible nulle.")
                rel = abs(ecart) / abs(c.valeur_cible) * 100
                return {"valeur_retenue": moyenne, "ecart": ecart, "z_score": None, "conforme": rel <= c.tolerance,
                        "detail": f"{_fmt(moyenne)}{u} pour une cible de {_fmt(c.valeur_cible)}{u} : écart {_fmt(rel.quantize(Decimal('0.01')))} % (admis ± {_fmt(c.tolerance)} %)"}
            return {"valeur_retenue": moyenne, "ecart": ecart, "z_score": None, "conforme": abs(ecart) <= c.tolerance,
                    "detail": f"{_fmt(moyenne)}{u} pour une cible de {_fmt(c.valeur_cible)}{u} : écart {_fmt(ecart)}{u} (admis ± {_fmt(c.tolerance)}{u})"}
        ok = (c.valeur_min is None or moyenne >= c.valeur_min) and (c.valeur_max is None or moyenne <= c.valeur_max)
        return {"valeur_retenue": moyenne, "ecart": None, "z_score": None, "conforme": ok,
                "detail": f"{_fmt(moyenne)}{u} ; plage admise {_fmt(c.valeur_min) or '…'} à {_fmt(c.valeur_max) or '…'}{u}"}
    if t in ("REPETABILITE", "REPRODUCTIBILITE"):
        etendue = max(vals) - min(vals)
        if c.tolerance_relative:
            if moyenne == 0:
                raise _err("Écart relatif impossible avec une moyenne nulle.")
            rel = etendue / abs(moyenne) * 100
            return {"valeur_retenue": moyenne, "ecart": rel, "z_score": None, "conforme": rel <= c.tolerance,
                    "detail": f"Écart entre mesures {_fmt(rel.quantize(Decimal('0.01')))} % de la moyenne (admis {_fmt(c.tolerance)} %)"}
        return {"valeur_retenue": moyenne, "ecart": etendue, "z_score": None, "conforme": etendue <= c.tolerance,
                "detail": f"Écart entre mesures {_fmt(etendue)}{u} (admis {_fmt(c.tolerance)}{u})"}
    # EIL : z fourni par l'organisateur, ou calculé (x - valeur assignée) / écart-type pour l'aptitude
    if z is None:
        if c.valeur_cible is None or not c.tolerance:
            raise _err("Indiquez le z-score communiqué par l'organisateur.", "z_score")
        z = (moyenne - c.valeur_cible) / c.tolerance
    z = z.quantize(Decimal("0.001"))
    return {"valeur_retenue": moyenne, "ecart": None, "z_score": z, "conforme": abs(z) <= c.z_max, "detail": f"z = {_fmt(z)} (|z| admis ≤ {_fmt(c.z_max)})"}


def _tendance(c, nouvelle):
    if not c.regle_tendance or c.valeur_cible is None or nouvelle is None:
        return None
    precedentes = list(c.controles.exclude(valeur_retenue__isnull=True).order_by("-date_controle", "-id").values_list("valeur_retenue", flat=True)[: c.regle_tendance - 1])
    serie = [nouvelle] + precedentes
    if len(serie) < c.regle_tendance:
        return None
    if all(v > c.valeur_cible for v in serie) or all(v < c.valeur_cible for v in serie):
        cote = "au-dessus" if nouvelle > c.valeur_cible else "en dessous"
        return f"Tendance : {c.regle_tendance} contrôles consécutifs {cote} de la cible"
    return None


# ---------------------------------------------------------------- Non-conformités
def ouvrir_nc(user, description, origine="AUTRE", gravite="MINEURE", service=None, essai=None):
    nc = NonConformite.objects.create(type_nc="INTERNE", gravite=gravite if gravite in dict(NonConformite.GRAVITE_CHOICES) else "MINEURE", description=description, essai=essai)
    suivi = SuiviNonConformite.objects.create(non_conformite=nc, origine=origine, service=service, ouverte_par=user)
    titre = f"Non-conformité {nc.numero} ouverte"
    notifier_utilisateurs_par_role("GESTIONNAIRE", titre=titre, message=description[:300], type_notification="ALERTE", priorite="HAUTE", lien="/app/controle-qualite#nc")
    notifier_admins(titre=titre, message=description[:300], lien="/app/controle-qualite#nc")
    return suivi


@transaction.atomic
def enregistrer_controle(user, critere, data):
    if critere.statut != "VALIDE":
        raise _err("Ce critère n'est pas validé : il ne peut pas encore servir aux contrôles.")
    valeurs = [str(v).strip() for v in (data.get("valeurs") or []) if str(v).strip()]
    res = evaluer(critere, valeurs, data.get("z_score"))
    jour = timezone.localdate()
    date_ctl = data.get("date_controle") or jour
    annee = jour.year
    ctl = ControleQualite(numero=f"CQ-{annee}-{CompteurSequence.suivant(f'CQ-{annee}'):04d}", critere=critere, date_controle=date_ctl, service_id=data.get("service") or critere.service_id,
                          technicien=user, equipement_id=data.get("equipement") or None, valeurs=valeurs, valeur_retenue=res["valeur_retenue"], ecart=res["ecart"], z_score=res["z_score"],
                          organisme=(data.get("organisme") or "")[:255], reference_externe=(data.get("reference_externe") or "")[:120], operateurs=(data.get("operateurs") or "")[:255],
                          resultat="CONFORME" if res["conforme"] else "NON_CONFORME", detail=res["detail"][:500], commentaire=data.get("commentaire") or "", cree_par=user)
    tendance = _tendance(critere, res["valeur_retenue"])
    ctl.anomalies = [tendance] if tendance else []
    ctl.save()
    if data.get("analyses"):
        ctl.analyses.set(data["analyses"])
    if not res["conforme"]:
        analyses = list(ctl.analyses.select_related("essai", "echantillon"))
        concernees = ", ".join(f"{a.libelle} ({a.echantillon.code_echantillon})" for a in analyses[:10]) or "aucune analyse rattachée"
        suivi = ouvrir_nc(user, f"Contrôle qualité {ctl.numero} non conforme - {critere.get_type_controle_display()} « {critere.libelle} » ({critere.methode.code}) : {res['detail']}. "
                                f"Analyses de la série : {concernees}.", "CONTROLE_QUALITE", "MINEURE", ctl.service, next((a.essai for a in analyses if a.essai_id), None))
        suivi.impact = f"Analyses de la série : {concernees}"
        suivi.save(update_fields=["impact"])
        ctl.non_conformite = suivi.non_conformite
        ctl.save(update_fields=["non_conformite"])
    elif tendance:
        notifier_utilisateurs_par_role("GESTIONNAIRE", titre=f"Contrôle qualité : {tendance.lower()}", message=f"{critere.libelle} ({critere.methode.code}), {ctl.numero}",
                                       type_notification="ALERTE", priorite="NORMALE", lien="/app/controle-qualite#cartes")
    return ctl


def traiter_nc(suivi, user, data):
    if suivi.statut == "CLOTUREE":
        raise _err("Cette non-conformité est clôturée.")
    for champ in ("analyse_causes", "impact"):
        if champ in data:
            setattr(suivi, champ, data[champ] or "")
    if "gravite" in data and data["gravite"] in dict(NonConformite.GRAVITE_CHOICES):
        NonConformite.objects.filter(pk=suivi.non_conformite_id).update(gravite=data["gravite"])
    if "responsable" in data:
        NonConformite.objects.filter(pk=suivi.non_conformite_id).update(responsable_id=data["responsable"] or None)
    if suivi.analyse_causes.strip():
        suivi.statut = "EN_TRAITEMENT"
    suivi.save()
    return suivi


def ajouter_action(suivi, user, data):
    if suivi.statut == "CLOTUREE":
        raise _err("Cette non-conformité est clôturée.")
    if data.get("type") not in ("CORRECTIVE", "PREVENTIVE") or not (data.get("description") or "").strip():
        raise _err("Type (corrective ou préventive) et description obligatoires.")
    a = ActionQualite.objects.create(non_conformite=suivi.non_conformite, type=data["type"], description=data["description"].strip(), responsable_id=data.get("responsable") or None, statut="EN_COURS")
    if suivi.statut == "OUVERTE":
        suivi.statut = "EN_TRAITEMENT"
        suivi.save(update_fields=["statut"])
    return a


def cloturer_action(action, user):
    if action.statut == "CLOTUREE":
        raise _err("Action déjà clôturée.")
    action.statut, action.date_cloture = "CLOTUREE", timezone.localdate()
    action.save(update_fields=["statut", "date_cloture"])
    return action


def cloturer_nc(suivi, user, commentaire, efficacite):
    if suivi.statut == "CLOTUREE":
        raise _err("Déjà clôturée.")
    if not suivi.analyse_causes.strip():
        raise _err("Renseignez l'analyse des causes avant de clôturer.")
    actions = list(suivi.non_conformite.actions.all())
    if not actions:
        raise _err("Au moins une action corrective est nécessaire avant la clôture.")
    if any(a.statut != "CLOTUREE" for a in actions):
        raise _err("Toutes les actions doivent être clôturées.")
    if not efficacite:
        raise _err("Vérifiez l'efficacité des actions avant de clôturer.")
    suivi.statut, suivi.commentaire_cloture, suivi.efficacite_verifiee, suivi.cloturee_par, suivi.cloturee_le = "CLOTUREE", commentaire or "", True, user, timezone.now()
    suivi.save()
    return suivi


# ---------------------------------------------------------------- Lien avec les fiches techniques (lot A4)
def verifier_serie(analyse, jour=None):
    """Messages bloquants pour la soumission d'une fiche : contrôle non conforme non clôturé sur la série, ou contrôle obligatoire manquant."""
    if analyse is None:
        return []
    jour = jour or timezone.localdate()
    debut = analyse.date_debut or jour
    msgs = []
    for ctl in analyse.controles_qualite.filter(resultat="NON_CONFORME").select_related("non_conformite__suivi_labo"):
        suivi = getattr(ctl.non_conformite, "suivi_labo", None) if ctl.non_conformite_id else None
        if suivi is None or suivi.statut != "CLOTUREE":
            msgs.append(f"Contrôle qualité {ctl.numero} non conforme sur cette série : traitez la non-conformité {ctl.non_conformite.numero if ctl.non_conformite_id else ''} avant de rendre le résultat.".replace("  ", " "))
    if analyse.methode_id:
        criteres = CritereControle.objects.filter(methode_id=analyse.methode_id, statut="VALIDE", obligatoire_par_serie=True)
        if analyse.service_id:
            criteres = criteres.filter(Q(service__isnull=True) | Q(service_id=analyse.service_id))
        for c in criteres:
            ok = c.controles.filter(resultat="CONFORME", date_controle__gte=debut, date_controle__lte=jour).exists()
            if not ok:
                msgs.append(f"Contrôle qualité requis pour la série : {c.get_type_controle_display().lower()} « {c.libelle} » (aucun contrôle conforme depuis le {debut:%d/%m/%Y}).")
    return msgs


def carte(c, n=30):
    pts = list(c.controles.exclude(valeur_retenue__isnull=True).order_by("-date_controle", "-id")[:n])
    pts.reverse()
    limites = {}
    if c.valeur_cible is not None and c.tolerance is not None:
        tol = c.tolerance * abs(c.valeur_cible) / 100 if c.tolerance_relative else c.tolerance
        if c.type_controle in ("TEMOIN", "CONTROLE_INTERNE"):
            limites = {"cible": _fmt(c.valeur_cible), "min": _fmt(c.valeur_cible - tol), "max": _fmt(c.valeur_cible + tol)}
    elif c.valeur_min is not None or c.valeur_max is not None:
        limites = {"cible": _fmt(c.valeur_cible), "min": _fmt(c.valeur_min), "max": _fmt(c.valeur_max)}
    return {"points": [{"numero": p.numero, "date": p.date_controle, "valeur": _fmt(p.valeur_retenue), "resultat": p.resultat, "z": _fmt(p.z_score)} for p in pts], "limites": limites}
