"""Lot 9 DFIR - Qualité et amélioration continue : questionnaires paramétrables et enquêtes, réclamations, non-conformités et
actions correctives et préventives (report dans le registre qualité de la DG), référentiels et contrôles, propositions d'amélioration.
Hypothèse à valider : délai de réponse aux réclamations (15 jours par défaut, modifiable par réclamation)."""
from datetime import timedelta
from decimal import Decimal

from django.conf import settings
from django.core.mail import send_mail
from django.db import transaction
from django.db.models import Q
from django.utils import timezone
from rest_framework.exceptions import ValidationError

from .models import (ActionCAPA, ControleExigence, EnqueteQualite, NonConformiteDFIR, PropositionAmelioration, ReclamationDFIR, ReponseEnquete, ValeurCritere)

SERVICE_PAR_DOMAINE = {"FORMATION": "Service Formation", "ASSISTANCE": "Service Assistance technique", "ETUDE": "Service Recherche et Innovation"}


def _numero(prefixe, modele, champ="numero"):
    base = f"{prefixe}-{timezone.localdate().year}-"
    n = modele.objects.filter(**{f"{champ}__startswith": base}).count() + 1
    while modele.objects.filter(**{champ: f"{base}{n:04d}"}).exists():
        n += 1
    return f"{base}{n:04d}"


# ---------------------------------------------------------------- Enquêtes
def creer_enquete(data, user, destinataires=None):
    e = EnqueteQualite.objects.create(**data, numero=_numero("ENQ", EnqueteQualite), cree_par=user)
    dests = list(destinataires or [])
    if e.session_id:
        dests += [(str(i.participant), i.participant.email) for i in e.session.inscriptions.filter(statut="INSCRIT").select_related("participant") if i.participant.email]
    if e.mission_id:
        m = e.mission
        mail_ = (m.contact.email if m.contact_id else "") or m.entreprise.email
        if mail_:
            dests.append((m.contact.nom if m.contact_id else m.entreprise.nom, mail_))
    vus = set()
    for nom, email in dests:
        if email and email.lower() not in vus:
            vus.add(email.lower())
            ReponseEnquete.objects.create(enquete=e, destinataire_nom=nom or "", destinataire_email=email)
    return e


def envoyer(e):
    if e.statut != "OUVERTE":
        raise ValidationError({"detail": "Enquête clôturée."})
    n = 0
    for r in e.reponses.filter(repondu_le__isnull=True):
        lien = f"{getattr(settings, 'FRONTEND_BASE_URL', '')}/dfir/qualite/enquete/{r.token}"
        send_mail(subject=f"Votre avis : {e.titre}", message=f"Bonjour {r.destinataire_nom},\n\nMerci de prendre quelques minutes pour répondre à notre questionnaire :\n{lien}\n\nLa DFIR - LANEMA",
                  from_email=getattr(settings, "DEFAULT_FROM_EMAIL", None), recipient_list=[r.destinataire_email], fail_silently=True)
        r.envoyee_le = timezone.now()
        r.save(update_fields=["envoyee_le"])
        n += 1
    return n


@transaction.atomic
def repondre(r, data):
    e = r.enquete
    if r.repondu_le:
        raise ValidationError({"detail": "Vous avez déjà répondu. Merci !"})
    if e.statut != "OUVERTE" or (e.date_cloture and e.date_cloture < timezone.localdate()):
        raise ValidationError({"detail": "Cette enquête est close."})
    valeurs = data.get("valeurs") or {}
    for c in e.questionnaire.criteres.all():
        v = valeurs.get(str(c.pk))
        vide = v in (None, "")
        if vide:
            if c.obligatoire:
                raise ValidationError({"detail": f"Réponse requise : « {c.libelle} »."})
            continue
        if c.type_critere == "TEXTE":
            ValeurCritere.objects.create(reponse=r, critere=c, texte=str(v)[:3000])
            continue
        try:
            num = Decimal(str(int(v) if c.type_critere == "OUI_NON" and isinstance(v, bool) else v))
        except Exception:
            raise ValidationError({"detail": f"Valeur invalide pour « {c.libelle} »."})
        borne = 1 if c.type_critere == "OUI_NON" else c.echelle_max
        bas = 0 if c.type_critere == "OUI_NON" else 1
        if not bas <= num <= borne:
            raise ValidationError({"detail": f"« {c.libelle} » : valeur entre {bas} et {borne}."})
        ValeurCritere.objects.create(reponse=r, critere=c, valeur=num)
    r.commentaire = (data.get("commentaire") or "")[:3000]
    r.repondu_le = timezone.now()
    r.save(update_fields=["commentaire", "repondu_le"])
    return r


def resultats(e):
    reps = e.reponses.filter(repondu_le__isnull=False)
    criteres = []
    satisfactions = []
    for c in e.questionnaire.criteres.all():
        vals = list(ValeurCritere.objects.filter(reponse__in=reps, critere=c))
        if c.type_critere == "TEXTE":
            criteres.append({"id": c.pk, "libelle": c.libelle, "type": c.type_critere, "textes": [v.texte for v in vals if v.texte]})
            continue
        nums = [float(v.valeur) for v in vals if v.valeur is not None]
        moy = round(sum(nums) / len(nums), 2) if nums else None
        maxi = 1 if c.type_critere == "OUI_NON" else c.echelle_max
        pct = round(moy / maxi * 100, 1) if moy is not None else None
        if pct is not None:
            satisfactions.append(pct)
        criteres.append({"id": c.pk, "libelle": c.libelle, "type": c.type_critere, "echelle_max": maxi, "moyenne": moy, "satisfaction": pct, "reponses": len(nums)})
    total = e.reponses.count()
    return {"destinataires": total, "repondants": reps.count(), "taux_reponse": round(reps.count() / total * 100, 1) if total else None,
            "satisfaction_globale": round(sum(satisfactions) / len(satisfactions), 1) if satisfactions else None, "criteres": criteres,
            "commentaires": [x for x in reps.values_list("commentaire", flat=True) if x]}


# ---------------------------------------------------------------- Réclamations
def enregistrer_reclamation(data, user):
    return ReclamationDFIR.objects.create(**data, numero=_numero("REC", ReclamationDFIR), enregistree_par=user)


def echeance(r):
    return r.date_reception + timedelta(days=r.delai_jours)


def qualifier(r, fondee, gravite, responsable, delai_jours=None):
    if r.statut != "OUVERTE":
        raise ValidationError({"detail": "Réclamation déjà qualifiée."})
    if fondee is None:
        raise ValidationError({"fondee": "Indiquer si la réclamation est fondée."})
    r.fondee, r.gravite, r.responsable = fondee, gravite or "MOYENNE", responsable
    if delai_jours:
        r.delai_jours = int(delai_jours)
    r.statut = "EN_TRAITEMENT"
    r.save()
    return r


def repondre_reclamation(r, analyse, reponse, jour=None):
    if r.statut != "EN_TRAITEMENT":
        raise ValidationError({"detail": "La réclamation doit être qualifiée et en traitement."})
    if not (reponse or "").strip():
        raise ValidationError({"reponse": "Réponse obligatoire."})
    r.analyse, r.reponse, r.date_reponse, r.statut = analyse or r.analyse, reponse, jour or timezone.localdate(), "REPONDUE"
    r.save()
    if r.contact_email:
        send_mail(subject=f"Réponse à votre réclamation {r.numero}", message=f"Bonjour,\n\n{reponse}\n\nLa DFIR - LANEMA",
                  from_email=getattr(settings, "DEFAULT_FROM_EMAIL", None), recipient_list=[r.contact_email], fail_silently=True)
    return r


def cloturer_reclamation(r):
    if r.statut != "REPONDUE":
        raise ValidationError({"detail": "Répondre au réclamant avant de clôturer."})
    if r.fondee and not r.non_conformites.exists():
        raise ValidationError({"detail": "Réclamation fondée : ouvrir la non-conformité correspondante avant la clôture."})
    r.statut, r.date_traitement = "TRAITEE", timezone.localdate()
    r.save(update_fields=["statut", "date_traitement"])
    return r


# ---------------------------------------------------------------- Non-conformités
def _report_dg(nc):
    """Report et synchronisation dans le registre de la DG (dg_qualite.NonConformiteQualite)."""
    from core.models import Service
    from dfir_socle.services import direction_dfir

    from dg_qualite.models import NonConformiteQualite

    statut = {"OUVERTE": "OUVERTE", "CLOTUREE": "CLOTUREE"}.get(nc.statut, "EN_TRAITEMENT")
    if nc.nc_dg_id is None:
        service = Service.objects.filter(nom=SERVICE_PAR_DOMAINE.get(nc.domaine, ""), direction=direction_dfir()).first()
        nc.nc_dg = NonConformiteQualite.objects.create(description=f"[DFIR {nc.numero}] {nc.description}"[:5000], gravite=nc.gravite, service_concerne=service, statut=statut)
        NonConformiteDFIR.objects.filter(pk=nc.pk).update(nc_dg=nc.nc_dg)
    else:
        NonConformiteQualite.objects.filter(pk=nc.nc_dg_id).update(statut=statut, gravite=nc.gravite,
                                                                 date_cloture=nc.verifie_le if nc.statut == "CLOTUREE" else None)


@transaction.atomic
def ouvrir_nc(data, user):
    nc = NonConformiteDFIR.objects.create(**data, numero=_numero("NC-DFIR", NonConformiteDFIR), cree_par=user)
    _report_dg(nc)
    return nc


@transaction.atomic
def analyser(nc, causes, correction=""):
    if nc.statut not in ("OUVERTE", "ANALYSEE"):
        raise ValidationError({"detail": "Analyse déjà validée."})
    if not (causes or "").strip():
        raise ValidationError({"causes": "Décrire les causes identifiées."})
    nc.causes, nc.correction, nc.statut = causes, correction or nc.correction, "ANALYSEE"
    nc.save()
    _report_dg(nc)
    return nc


def maj_statut_actions(nc):
    """ANALYSEE ou ACTIONS : passe à ACTIONS dès qu'une action existe, à A_VERIFIER quand toutes sont réalisées."""
    if nc.statut not in ("ANALYSEE", "ACTIONS"):
        return nc
    actions = list(nc.actions.all())
    if actions and all(a.statut == "REALISEE" for a in actions):
        nc.statut = "A_VERIFIER"
    elif actions:
        nc.statut = "ACTIONS"
    nc.save(update_fields=["statut"])
    _report_dg(nc)
    return nc


@transaction.atomic
def verifier(nc, user, efficace, commentaire):
    if nc.statut != "A_VERIFIER":
        raise ValidationError({"detail": "Toutes les actions doivent être réalisées avant la vérification d'efficacité."})
    if nc.responsable_id == user.pk:
        raise ValidationError({"detail": "L'efficacité est vérifiée par une autre personne que le responsable de la non-conformité."})
    if not (commentaire or "").strip():
        raise ValidationError({"verification": "Décrire la vérification réalisée."})
    nc.efficace, nc.verification, nc.verifie_par, nc.verifie_le = efficace, commentaire, user, timezone.localdate()
    nc.statut = "CLOTUREE" if efficace else "ACTIONS"  # inefficace : de nouvelles actions sont nécessaires
    nc.save()
    _report_dg(nc)
    return nc


def ajouter_action(nc, data):
    if nc.statut not in ("ANALYSEE", "ACTIONS"):
        raise ValidationError({"detail": "Analyser les causes avant de définir les actions (ou non-conformité close)."})
    a = ActionCAPA.objects.create(non_conformite=nc, **data)
    maj_statut_actions(nc)
    return a


def realiser_action(a, commentaire="", jour=None):
    a.statut, a.realisee_le, a.commentaire = "REALISEE", jour or timezone.localdate(), commentaire or a.commentaire
    a.save()
    maj_statut_actions(a.non_conformite)
    return a


# ---------------------------------------------------------------- Référentiels et propositions
def conformite(referentiel):
    exigences = referentiel.exigences.filter(applicable=True)
    derniers = []
    for x in exigences:
        c = x.controles.exclude(resultat="NON_APPLICABLE").first()
        derniers.append(c.resultat if c else None)
    controlees = [d for d in derniers if d]
    return {"exigences": len(derniers), "controlees": len(controlees), "conformes": controlees.count("CONFORME"), "ecarts": controlees.count("ECART"),
            "taux_conformite": round(controlees.count("CONFORME") / len(controlees) * 100, 1) if controlees else None}


@transaction.atomic
def enregistrer_controle(exigence, data, user, avec_nc=True):
    c = ControleExigence.objects.create(exigence=exigence, controle_par=user, **data)
    if c.resultat == "ECART" and avec_nc:
        c.non_conformite = ouvrir_nc({"origine": "CONTROLE", "domaine": exigence.domaine, "gravite": "MINEURE", "date_detection": c.date_controle,
                                      "description": f"Écart sur l'exigence {exigence.referentiel.code} {exigence.reference} : {c.constat or exigence.libelle}"[:2000],
                                      "responsable": exigence.responsable}, user)
        c.save(update_fields=["non_conformite"])
    return c


def creer_proposition(data, user):
    return PropositionAmelioration.objects.create(**data, numero=_numero("AMEL", PropositionAmelioration), proposee_par=user)


def decider_proposition(p, statut, motif="", responsable=None, echeance=None, resultat=""):
    transitions = {"PROPOSEE": ("RETENUE", "REJETEE"), "RETENUE": ("EN_COURS", "REALISEE"), "EN_COURS": ("REALISEE",)}
    if statut not in transitions.get(p.statut, ()):
        raise ValidationError({"detail": "Transition impossible."})
    if statut == "REJETEE" and not (motif or "").strip():
        raise ValidationError({"motif": "Motif obligatoire."})
    if statut == "REALISEE" and not (resultat or "").strip():
        raise ValidationError({"resultat": "Décrire le bénéfice constaté."})
    p.statut, p.motif = statut, motif or p.motif
    if responsable is not None:
        p.responsable = responsable
    if echeance:
        p.echeance = echeance
    if statut == "REALISEE":
        p.resultat, p.realisee_le = resultat, timezone.localdate()
        if p.formation_id:  # alimente l'indicateur historique « améliorations de programme »
            from .models import AmeliorationProgramme

            AmeliorationProgramme.objects.create(formation=p.formation, description=f"{p.numero} {p.titre}")
    p.save()
    return p


# ---------------------------------------------------------------- Tableau de bord
def tableau_de_bord(annee=None):
    annee = annee or timezone.localdate().year
    jour = timezone.localdate()
    recs = ReclamationDFIR.objects.filter(date_reception__year=annee)
    ouvertes = ReclamationDFIR.objects.exclude(statut="TRAITEE")
    en_retard = [r for r in ouvertes.exclude(statut="REPONDUE") if echeance(r) < jour]
    repondues = [r for r in recs.filter(date_reponse__isnull=False)]
    delais = [(r.date_reponse - r.date_reception).days for r in repondues]
    ncs = NonConformiteDFIR.objects.all()
    enquetes = EnqueteQualite.objects.filter(created_at__year=annee)
    sats = [x for x in (resultats(e)["satisfaction_globale"] for e in enquetes) if x is not None]
    return {
        "annee": annee,
        "reclamations": {"annee": recs.count(), "ouvertes": ouvertes.count(), "en_retard": len(en_retard), "fondees": recs.filter(fondee=True).count(),
                         "delai_moyen_jours": round(sum(delais) / len(delais), 1) if delais else None,
                         "dans_les_delais": round(sum(1 for r in repondues if r.date_reponse <= echeance(r)) / len(repondues) * 100, 1) if repondues else None},
        "non_conformites": {s: ncs.filter(statut=s).count() for s, _ in NonConformiteDFIR.STATUTS},
        "actions_en_retard": ActionCAPA.objects.exclude(statut="REALISEE").filter(echeance__lt=jour).count(),
        "efficacite": {"efficaces": ncs.filter(efficace=True).count(), "verifiees": ncs.filter(efficace__isnull=False).count()},
        "enquetes": enquetes.count(), "satisfaction_moyenne": round(sum(sats) / len(sats), 1) if sats else None,
        "propositions": {s: PropositionAmelioration.objects.filter(statut=s).count() for s, _ in PropositionAmelioration.STATUTS},
        "reclamations_en_retard": [{"id": r.pk, "numero": r.numero, "objet": r.objet, "echeance": echeance(r), "retard_jours": (jour - echeance(r)).days} for r in en_retard[:10]],
    }


def nc_a_traiter_par(user):
    return NonConformiteDFIR.objects.filter(Q(responsable=user) | Q(actions__responsable=user)).exclude(statut="CLOTUREE").distinct()
