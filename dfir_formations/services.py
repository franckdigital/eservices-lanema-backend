"""Lot 2 DFIR - Gestion des formations : demandes, sessions et séances, inscriptions, émargement, évaluations, attestations, plan annuel.

Hypothèses à valider avec la DFIR : barème sur 20, note et assiduité minimales définies par formation (vides = non contrôlées),
attestation de participation délivrée dès une séance suivie, certificat réservé aux formations certifiantes réussies.
"""
from datetime import datetime
from decimal import Decimal

from django.db import transaction
from django.db.models import Count, Q, Sum
from django.utils import timezone
from rest_framework.exceptions import ValidationError

from .models import (DemandeFormation, Emargement, InscriptionParticipant, LignePlanFormation, PlanFormation, SeanceSession,
                     SessionFormation)

OBJET_DEMANDE = "dfir_formations.DemandeFormation"


def _numero(prefixe, modele, champ="numero", annee=None):
    annee = annee or timezone.localdate().year
    base = f"{prefixe}-{annee}-"
    n = modele.objects.filter(**{f"{champ}__startswith": base}).count() + 1
    while modele.objects.filter(**{champ: f"{base}{n:04d}"}).exists():
        n += 1
    return f"{base}{n:04d}"


def _nom(u):
    return (u.get_full_name() or u.username) if u else None


# ---------------------------------------------------------------- Demandes de formation
def creer_demande(data, user):
    d = DemandeFormation(**data, cree_par=user)
    d.numero = _numero("DF", DemandeFormation)
    d.save()
    return d


@transaction.atomic
def soumettre_demande(d, user, request=None):
    from workflow import engine
    from workflow.models import CircuitValidation

    if d.statut != "BROUILLON":
        raise ValidationError({"detail": "Seule une demande en brouillon peut être soumise."})
    circuit = CircuitValidation.objects.filter(code="DFIR_DEMANDE_FORMATION").first()
    if circuit is None:
        raise ValidationError({"detail": "Circuit DFIR_DEMANDE_FORMATION absent : lancer setup_dfir_lot1."})
    try:
        inst = engine.demarrer(circuit, objet_type=OBJET_DEMANDE, objet_id=d.pk, objet_ref=d.numero,
                               libelle=f"Demande de formation : {d.intitule}", demandeur=user, request=request)
    except engine.ValidationError as e:
        raise ValidationError({"detail": str(e)})
    d.instance_validation, d.statut = inst, "EN_VALIDATION"
    d.save(update_fields=["instance_validation", "statut", "updated_at"])
    if inst.statut != "EN_COURS":
        appliquer_decision(inst)
    return d


def appliquer_decision(instance):
    if instance.objet_type != OBJET_DEMANDE:
        return
    d = DemandeFormation.objects.filter(pk=instance.objet_id, statut="EN_VALIDATION").first()
    if d is None:
        return
    d.statut = "VALIDEE" if instance.statut == "APPROUVEE" else "REJETEE"
    if d.statut == "REJETEE":
        a = instance.actions.filter(decision="REJETE").order_by("-created_at").first()
        d.motif = a.commentaire if a else ""
    d.save(update_fields=["statut", "motif", "updated_at"])


@transaction.atomic
def planifier_demande(d, data, user):
    """Crée la session répondant à une demande validée (et la formation sur mesure si besoin)."""
    from .models import Formation

    if d.statut != "VALIDEE":
        raise ValidationError({"detail": "La demande doit être validée avant d'être planifiée."})
    formation = d.formation
    if formation is None:
        formation = Formation.objects.create(reference=_numero("FSM", Formation, "reference"), titre=d.intitule, type_formation="SUR_MESURE",
                                             modalite="EN_LIGNE" if d.lieu_souhaite == "EN_LIGNE" else "PRESENTIEL",
                                             programme=d.programme_propose, objectifs=d.besoin, duree_heures=data.get("duree_heures") or 0)
    debut = data.get("date_debut")
    if not debut:
        raise ValidationError({"date_debut": "Date de début obligatoire."})
    s = SessionFormation.objects.create(formation=formation, entreprise=d.entreprise, date_debut=debut, date_fin_prevue=data.get("date_fin_prevue"),
                                        capacite_max=data.get("capacite_max") or d.nombre_participants, demande=d,
                                        lieu=data.get("lieu", "") or ("" if d.lieu_souhaite == "LANEMA" else d.get_lieu_souhaite_display()),
                                        code=_numero("SES", SessionFormation, "code"))
    d.statut = "PLANIFIEE"
    d.save(update_fields=["statut", "updated_at"])
    return s


# ---------------------------------------------------------------- Sessions et séances
def _bornes(seance):
    tz = timezone.get_current_timezone()
    return (timezone.make_aware(datetime.combine(seance.date, seance.heure_debut), tz),
            timezone.make_aware(datetime.combine(seance.date, seance.heure_fin), tz))


def conflits_seance(seance):
    """Conflits de salle (toutes réservations des moyens généraux) et de formateur (autres séances DFIR)."""
    from daaf_moyens_generaux.models import ReservationSalle

    debut, fin = _bornes(seance)
    res = []
    if seance.salle_id:
        qs = ReservationSalle.objects.filter(salle_id=seance.salle_id, date_debut__lt=fin, date_fin__gt=debut)
        if seance.reservation_id:
            qs = qs.exclude(pk=seance.reservation_id)
        for r in qs[:5]:
            res.append(f"Salle {r.salle.nom} déjà réservée de {timezone.localtime(r.date_debut):%d/%m %H:%M} à {timezone.localtime(r.date_fin):%H:%M} ({r.motif or 'sans motif'}).")
    if seance.formateur_id:
        autres = SeanceSession.objects.filter(formateur_id=seance.formateur_id, date=seance.date, heure_debut__lt=seance.heure_fin,
                                              heure_fin__gt=seance.heure_debut).exclude(session__statut="ANNULEE")
        if seance.pk:
            autres = autres.exclude(pk=seance.pk)
        for a in autres.select_related("session__formation")[:5]:
            res.append(f"Formateur déjà affecté le {a.date:%d/%m} de {a.heure_debut:%H:%M} à {a.heure_fin:%H:%M} ({a.session.formation.titre}).")
        # Lot 3 : indisponibilités déclarées et affectations bloquantes (missions...)
        from dfir_formateurs.services import conflits_hors_seances

        res += conflits_hors_seances(seance.formateur, seance.date, seance.date)
    return res


def _synchroniser_dates(session):
    seances = list(session.seances.all())
    if not seances:
        return
    debut, _ = _bornes(seances[0])
    _, fin = _bornes(max(seances, key=lambda x: (x.date, x.heure_fin)))
    session.date_debut, session.date_fin_prevue = debut, fin
    session.save(update_fields=["date_debut", "date_fin_prevue"])


@transaction.atomic
def enregistrer_seance(session, data, seance=None):
    from daaf_moyens_generaux.models import ReservationSalle

    if session.statut in ("TERMINEE", "ANNULEE"):
        raise ValidationError({"detail": "Session close : séances non modifiables."})
    seance = seance or SeanceSession(session=session)
    for k in ("date", "heure_debut", "heure_fin", "intitule", "formateur", "salle"):
        if k in data:
            setattr(seance, k, data[k])
    if seance.salle_id is None and "salle" not in data and session.salle_id:
        seance.salle_id = session.salle_id
    if seance.heure_fin <= seance.heure_debut:
        raise ValidationError({"heure_fin": "L'heure de fin doit suivre l'heure de début."})
    conflits = conflits_seance(seance)
    if conflits:
        raise ValidationError({"detail": " ".join(conflits)})
    seance.save()
    debut, fin = _bornes(seance)
    motif = f"DFIR - {session.code or session.pk} - {session.formation.titre}"[:255]
    if seance.salle_id:
        if seance.reservation_id:
            ReservationSalle.objects.filter(pk=seance.reservation_id).update(salle_id=seance.salle_id, date_debut=debut, date_fin=fin, motif=motif)
        else:
            seance.reservation = ReservationSalle.objects.create(salle_id=seance.salle_id, date_debut=debut, date_fin=fin, motif=motif)
            seance.save(update_fields=["reservation"])
    elif seance.reservation_id:
        r = seance.reservation
        seance.reservation = None
        seance.save(update_fields=["reservation"])
        r.delete()
    _synchroniser_dates(session)
    return seance


@transaction.atomic
def supprimer_seance(seance):
    if seance.emargements.exists():
        raise ValidationError({"detail": "Cette séance a déjà un émargement : elle ne peut plus être supprimée."})
    session = seance.session
    if seance.reservation_id:
        seance.reservation.delete()
    seance.delete()
    _synchroniser_dates(session)


@transaction.atomic
def annuler_session(session, motif=""):
    if session.statut == "TERMINEE":
        raise ValidationError({"detail": "Une session terminée ne peut pas être annulée."})
    for s in session.seances.filter(reservation__isnull=False).select_related("reservation"):
        r = s.reservation
        s.reservation = None
        s.save(update_fields=["reservation"])
        r.delete()
    session.statut = "ANNULEE"
    session.save(update_fields=["statut"])
    return session


def formateurs_session(session):
    ids = {session.formateur_id} | set(session.formateurs_associes.values_list("pk", flat=True)) | set(session.seances.values_list("formateur_id", flat=True))
    ids.discard(None)
    return ids


def est_formateur_de(user, session):
    f = getattr(user, "formateur_dfir", None)
    return bool(f and f.pk in formateurs_session(session))


# ---------------------------------------------------------------- Inscriptions et liste d'attente
def places_occupees(session):
    return session.inscriptions.filter(statut="INSCRIT", abandon=False).count()


@transaction.atomic
def inscrire(session, participant):
    session = SessionFormation.objects.select_for_update().get(pk=session.pk)
    if session.statut in ("TERMINEE", "ANNULEE"):
        raise ValidationError({"detail": "Les inscriptions sont closes pour cette session."})
    existante = session.inscriptions.filter(participant=participant).exclude(statut="ANNULE").first()
    if existante:
        raise ValidationError({"detail": f"{participant} est déjà inscrit(e) à cette session."})
    if session.capacite_max and places_occupees(session) >= session.capacite_max:
        rang = (session.inscriptions.filter(statut="LISTE_ATTENTE").aggregate(m=Count("pk"))["m"] or 0) + 1
        return InscriptionParticipant.objects.create(session=session, participant=participant, statut="LISTE_ATTENTE", rang_attente=rang)
    return InscriptionParticipant.objects.create(session=session, participant=participant, statut="INSCRIT")


def _renumeroter_attente(session):
    for i, ins in enumerate(session.inscriptions.filter(statut="LISTE_ATTENTE").order_by("rang_attente", "date_inscription"), 1):
        if ins.rang_attente != i:
            ins.rang_attente = i
            ins.save(update_fields=["rang_attente"])


@transaction.atomic
def annuler_inscription(ins, motif=""):
    """Annule une inscription ; une place libérée profite au premier de la liste d'attente (renvoyé)."""
    if ins.statut == "ANNULE":
        raise ValidationError({"detail": "Inscription déjà annulée."})
    if ins.emargements.filter(present=True).exists():
        raise ValidationError({"detail": "Le participant a déjà suivi une séance : déclarer un abandon plutôt qu'une annulation."})
    liberait = ins.statut == "INSCRIT"
    ins.statut, ins.rang_attente, ins.observation = "ANNULE", None, (motif or ins.observation)[:255]
    ins.save(update_fields=["statut", "rang_attente", "observation"])
    promu = None
    s = ins.session
    if liberait and not (s.capacite_max and places_occupees(s) >= s.capacite_max):
        promu = s.inscriptions.filter(statut="LISTE_ATTENTE").order_by("rang_attente", "date_inscription").first()
        if promu:
            promu.statut, promu.rang_attente = "INSCRIT", None
            promu.save(update_fields=["statut", "rang_attente"])
    _renumeroter_attente(s)
    return promu


# ---------------------------------------------------------------- Émargement, assiduité, résultats
@transaction.atomic
def emarger(seance, lignes, user):
    """lignes : [{inscription, present, retard, motif_absence}]"""
    if seance.emargement_clos:
        raise ValidationError({"detail": "L'émargement de cette séance est clos."})
    if seance.date > timezone.localdate():
        raise ValidationError({"detail": "On ne peut pas émarger une séance à venir."})
    valides = set(seance.session.inscriptions.filter(statut="INSCRIT").values_list("pk", flat=True))
    for l in lignes:
        iid = int(l.get("inscription"))
        if iid not in valides:
            raise ValidationError({"detail": f"Inscription {iid} hors de cette session ou non confirmée."})
        Emargement.objects.update_or_create(seance=seance, inscription_id=iid, defaults={
            "present": bool(l.get("present")), "retard": bool(l.get("retard")) and bool(l.get("present")),
            "motif_absence": "" if l.get("present") else (l.get("motif_absence") or "")[:255], "saisi_par": user})
    s = seance.session
    if s.statut == "PLANIFIEE":
        s.statut = "EN_COURS"
        s.save(update_fields=["statut"])
    return seance


def assiduite(ins, nb_seances=None):
    """Pourcentage de séances émargées où le participant était présent (None si aucune séance émargée)."""
    nb = nb_seances if nb_seances is not None else SeanceSession.objects.filter(session_id=ins.session_id, emargements__isnull=False).distinct().count()
    if not nb:
        return None
    return round(ins.emargements.filter(present=True).count() / nb * 100, 1)


def _reussite_auto(ins, formation, taux):
    if formation.note_reussite is None or ins.note_finale is None:
        return None
    ok = ins.note_finale >= formation.note_reussite
    if formation.assiduite_min is not None:
        ok = ok and taux is not None and taux >= formation.assiduite_min
    return ok


@transaction.atomic
def saisir_resultats(session, lignes):
    """lignes : [{inscription, note_initiale, note_finale, reussite (si pas de règle automatique), observation}]"""
    if session.statut in ("ANNULEE", "TERMINEE"):
        raise ValidationError({"detail": "Session close : les résultats sont figés à la clôture."})
    f = session.formation
    nb = session.seances.filter(emargements__isnull=False).distinct().count()
    for l in lignes:
        ins = session.inscriptions.filter(pk=l.get("inscription"), statut="INSCRIT").first()
        if ins is None:
            raise ValidationError({"detail": f"Inscription {l.get('inscription')} introuvable dans cette session."})
        for champ in ("note_initiale", "note_finale"):
            if champ in l:
                v = l[champ]
                v = None if v in (None, "") else Decimal(str(v))
                if v is not None and not (0 <= v <= 20):
                    raise ValidationError({"detail": "Les notes sont sur 20."})
                setattr(ins, champ, v)
        if "observation" in l:
            ins.observation = (l["observation"] or "")[:255]
        if "abandon" in l:
            ins.abandon = bool(l["abandon"])
        auto = _reussite_auto(ins, f, assiduite(ins, nb))
        if auto is not None:
            ins.reussite = auto
        elif "reussite" in l:
            ins.reussite = l["reussite"]
        if ins.abandon:
            ins.reussite = False
        ins.save()
    return session


@transaction.atomic
def cloturer_session(session):
    if session.statut in ("TERMINEE", "ANNULEE"):
        raise ValidationError({"detail": "Session déjà close."})
    nb = session.seances.filter(emargements__isnull=False).distinct().count()
    if session.seances.exists() and not nb:
        raise ValidationError({"detail": "Aucun émargement saisi : la session ne peut pas être clôturée."})
    for ins in session.inscriptions.filter(statut="INSCRIT"):
        t = assiduite(ins, nb)
        if t is not None:
            ins.present = t > 0
        auto = _reussite_auto(ins, session.formation, t)
        if auto is not None:
            ins.reussite = auto
        ins.save(update_fields=["present", "reussite"])
    session.seances.update(emargement_clos=True)
    session.statut, session.date_fin_reelle = "TERMINEE", timezone.now()
    # évaluation agrégée de la session (fiches de satisfaction des participants)
    notes = session.inscriptions.filter(note_session__isnull=False)
    if notes.exists():
        session.evaluation_session = round(sum(i.note_session for i in notes) / notes.count())
        nf = session.inscriptions.filter(note_formateur__isnull=False)
        session.evaluation_formateur = round(sum(i.note_formateur for i in nf) / nf.count()) if nf.exists() else None
    session.save()
    return session


# ---------------------------------------------------------------- Attestations et certificats
def eligibilite(ins, nb=None):
    """(type_document, raison) ; type_document None si rien à délivrer."""
    if ins.statut != "INSCRIT" or ins.abandon:
        return None, "Inscription annulée, en attente ou abandon."
    taux = assiduite(ins, nb)
    if ins.session.formation.certifiante:
        if ins.reussite:
            return "CERTIFICAT", "Formation certifiante réussie."
        if ins.reussite is False and (taux or ins.present):
            return "ATTESTATION", "Échec à l'évaluation : attestation de participation."
        return None, "Résultat non saisi."
    if taux or ins.present:
        return "ATTESTATION", "Participation constatée."
    return None, "Aucune présence constatée."


@transaction.atomic
def delivrer_documents(session):
    from dfir_elearning.models import CertificatFormation

    if session.statut != "TERMINEE":
        raise ValidationError({"detail": "Clôturer la session avant de délivrer les attestations."})
    nb = session.seances.filter(emargements__isnull=False).distinct().count()
    crees = []
    for ins in session.inscriptions.filter(statut="INSCRIT").select_related("session__formation", "participant"):
        if CertificatFormation.objects.filter(inscription=ins).exists():
            continue
        typ, _ = eligibilite(ins, nb)
        if typ is None:
            continue
        prefixe = "CERT-DFIR" if typ == "CERTIFICAT" else "ATT-DFIR"
        c = CertificatFormation.objects.create(inscription=ins, type_document=typ, numero=_numero(prefixe, CertificatFormation))
        if typ == "CERTIFICAT" and not ins.certifie:
            ins.certifie = True
            ins.save(update_fields=["certifie"])
        crees.append(c)
    return crees


def annuler_document(cert, motif):
    if not (motif or "").strip():
        raise ValidationError({"motif": "Motif obligatoire."})
    cert.annule, cert.motif_annulation = True, motif[:255]
    cert.save(update_fields=["annule", "motif_annulation"])
    if cert.type_document == "CERTIFICAT":
        InscriptionParticipant.objects.filter(pk=cert.inscription_id).update(certifie=False)
    return cert


# ---------------------------------------------------------------- Plan annuel
def suivi_plan(plan):
    lignes = []
    tot = {"sessions_prevues": 0, "sessions_realisees": 0, "participants_prevus": 0, "participants_formes": 0, "budget_prevu": Decimal(0),
           "cout_realise": Decimal(0), "recettes_prevues": Decimal(0)}
    for l in plan.lignes.select_related("formation", "responsable"):
        ss = l.sessions.exclude(statut="ANNULEE")
        realisees = ss.filter(statut="TERMINEE")
        formes = InscriptionParticipant.objects.filter(session__in=realisees, statut="INSCRIT", abandon=False).count()
        cout = realisees.aggregate(t=Sum("cout_revient"))["t"] or Decimal(0)
        lignes.append({"id": l.pk, "intitule": l.intitule, "formation": l.formation_id, "formation_titre": l.formation.titre if l.formation else None,
                       "public_cible": l.public_cible, "trimestre": l.trimestre, "sessions_prevues": l.sessions_prevues, "sessions_programmees": ss.count(),
                       "sessions_realisees": realisees.count(), "participants_prevus": l.participants_prevus, "participants_formes": formes,
                       "budget_prevu": l.budget_prevu, "cout_realise": cout, "recettes_prevues": l.recettes_prevues,
                       "responsable": l.responsable_id, "responsable_nom": _nom(l.responsable),
                       "taux_realisation": round(realisees.count() / l.sessions_prevues * 100, 1) if l.sessions_prevues else None})
        for k in ("sessions_prevues", "participants_prevus", "budget_prevu", "recettes_prevues"):
            tot[k] += getattr(l, k)
        tot["sessions_realisees"] += realisees.count()
        tot["participants_formes"] += formes
        tot["cout_realise"] += cout
    tot["taux_realisation"] = round(tot["sessions_realisees"] / tot["sessions_prevues"] * 100, 1) if tot["sessions_prevues"] else None
    return {"lignes": lignes, "totaux": tot}


def valider_plan(plan, user):
    if plan.statut != "BROUILLON":
        raise ValidationError({"detail": "Seul un plan en brouillon peut être validé."})
    if not plan.lignes.exists():
        raise ValidationError({"detail": "Le plan ne contient aucune action de formation."})
    plan.statut, plan.valide_par, plan.valide_le = "VALIDE", user, timezone.now()
    plan.save(update_fields=["statut", "valide_par", "valide_le"])
    return plan


# ---------------------------------------------------------------- Tableau de bord
def tableau_de_bord(annee=None):
    annee = annee or timezone.localdate().year
    sessions = SessionFormation.objects.filter(date_debut__year=annee)
    ins = InscriptionParticipant.objects.filter(session__in=sessions)
    actives = ins.filter(statut="INSCRIT")
    evalues = actives.filter(reussite__isnull=False)
    from dfir_elearning.models import CertificatFormation

    aujourd_hui = timezone.localdate()
    prochaines = SeanceSession.objects.filter(date__gte=aujourd_hui).exclude(session__statut="ANNULEE").select_related("session__formation", "salle", "formateur__user")[:8]
    plan = PlanFormation.objects.filter(annee=annee).first()
    return {
        "annee": annee,
        "demandes": {s: DemandeFormation.objects.filter(statut=s).count() for s, _ in DemandeFormation.STATUTS},
        "sessions": {s: sessions.filter(statut=s).count() for s, _ in SessionFormation.STATUT_CHOICES},
        "inscrits": actives.count(),
        "liste_attente": ins.filter(statut="LISTE_ATTENTE").count(),
        "taux_reussite": round(evalues.filter(reussite=True).count() / evalues.count() * 100, 1) if evalues.exists() else None,
        "documents_delivres": CertificatFormation.objects.filter(inscription__session__in=sessions, annule=False).count(),
        "plan": {"id": plan.pk, "statut": plan.statut, **{k: v for k, v in suivi_plan(plan)["totaux"].items()}} if plan else None,
        "prochaines_seances": [{"id": s.pk, "session": s.session_id, "formation": s.session.formation.titre, "date": s.date, "heure_debut": s.heure_debut,
                                "heure_fin": s.heure_fin, "salle": s.salle.nom if s.salle else (s.session.lieu or None),
                                "formateur": s.formateur.nom_complet if s.formateur else None} for s in prochaines],
        "a_traiter": {
            "demandes_validees_a_planifier": DemandeFormation.objects.filter(statut="VALIDEE").count(),
            "sessions_a_cloturer": SessionFormation.objects.filter(statut="EN_COURS", date_fin_prevue__lt=timezone.now()).count(),
            "sessions_sans_seance": SessionFormation.objects.filter(statut="PLANIFIEE", seances__isnull=True).count(),
            "sessions_closes_sans_attestation": SessionFormation.objects.filter(statut="TERMINEE", inscriptions__statut="INSCRIT", inscriptions__certificat__isnull=True)
                                                .filter(Q(inscriptions__present=True) | Q(inscriptions__reussite=True)).distinct().count(),
        },
    }
