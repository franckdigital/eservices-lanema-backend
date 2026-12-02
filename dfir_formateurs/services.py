"""Lot 3 DFIR - Formateurs et experts : répertoire, disponibilités et conflits, interventions, évaluations, vacations.

Hypothèses à valider : le tarif horaire est convenu avec chaque intervenant externe (aucun barème n'est imposé) ;
les formateurs internes ne donnent pas lieu à vacation (règles de rémunération à cadrer) ; seules les séances
émargées comptent comme heures réalisées.
"""
from datetime import date, datetime, timedelta
from decimal import Decimal

from django.db import transaction
from django.db.models import Avg, Q
from django.utils import timezone
from rest_framework.exceptions import ValidationError

from .models import AffectationIntervenant, EvaluationIntervenant, FormateurDFIR, Indisponibilite, LigneVacation, QualificationIntervenant, Vacation

D0 = Decimal("0")


def _numero(prefixe, modele, champ="numero"):
    base = f"{prefixe}-{timezone.localdate().year}-"
    n = modele.objects.filter(**{f"{champ}__startswith": base}).count() + 1
    while modele.objects.filter(**{champ: f"{base}{n:04d}"}).exists():
        n += 1
    return f"{base}{n:04d}"


def duree_h(seance):
    d = datetime.combine(date.min, seance.heure_fin) - datetime.combine(date.min, seance.heure_debut)
    return (Decimal(d.seconds) / Decimal(3600)).quantize(Decimal("0.1"))


# ---------------------------------------------------------------- Séances et interventions
def seances_de(f):
    """Séances animées par l'intervenant : affecté à la séance, ou formateur principal d'une séance sans formateur désigné."""
    from dfir_formations.models import SeanceSession

    return (SeanceSession.objects.filter(Q(formateur=f) | Q(formateur__isnull=True, session__formateur=f)).exclude(session__statut="ANNULEE")
            .select_related("session__formation", "salle"))


def _emargee(seance):
    return seance.emargements.exists()


def interventions(f, annee=None):
    from dfir_formations.models import SessionFormation

    sessions = SessionFormation.objects.filter(Q(formateur=f) | Q(formateurs_associes=f) | Q(seances__formateur=f)).distinct().select_related("formation")
    if annee:
        sessions = sessions.filter(date_debut__year=annee)
    mes = list(seances_de(f).prefetch_related("emargements"))
    res = []
    for s in sessions.order_by("-date_debut"):
        sq = [x for x in mes if x.session_id == s.pk]
        role = "Formateur principal" if s.formateur_id == f.pk else "Co-formateur"
        res.append({"type": "SESSION", "type_libelle": "Session de formation", "id": s.pk, "reference": s.code, "libelle": s.formation.titre, "role": role,
                    "date_debut": timezone.localtime(s.date_debut).date(), "date_fin": timezone.localtime(s.date_fin_prevue).date() if s.date_fin_prevue else None,
                    "heures_prevues": sum((duree_h(x) for x in sq), D0), "heures_realisees": sum((duree_h(x) for x in sq if x.emargements.all()), D0),
                    "statut": s.get_statut_display(), "seances": len(sq), "evaluation_participants": s.evaluation_formateur if s.formateur_id == f.pk else None})
    aff = f.affectations.exclude(statut="ANNULEE")
    if annee:
        aff = aff.filter(date_debut__year=annee)
    for a in aff:
        res.append({"type": a.type_activite, "type_libelle": a.get_type_activite_display(), "id": a.pk, "reference": a.reference, "libelle": a.libelle,
                    "role": a.get_role_display(), "date_debut": a.date_debut, "date_fin": a.date_fin, "heures_prevues": a.heures_prevues,
                    "heures_realisees": a.heures_realisees or D0, "statut": a.get_statut_display(), "seances": None, "evaluation_participants": None})
    return sorted(res, key=lambda r: r["date_debut"] or date.min, reverse=True)


# ---------------------------------------------------------------- Disponibilités et conflits
def conflits_hors_seances(f, debut, fin, exclure_affectation=None):
    """Indisponibilités et affectations bloquantes chevauchant [debut, fin] (dates)."""
    res = []
    for i in f.indisponibilites.filter(date_debut__lte=fin, date_fin__gte=debut):
        res.append(f"{f.nom_complet} indisponible du {i.date_debut:%d/%m} au {i.date_fin:%d/%m} ({i.get_motif_display().lower()}).")
    aff = f.affectations.filter(bloquant=True, date_debut__lte=fin, date_fin__gte=debut).exclude(statut="ANNULEE")
    if exclure_affectation:
        aff = aff.exclude(pk=exclure_affectation)
    for a in aff:
        res.append(f"{f.nom_complet} affecté(e) du {a.date_debut:%d/%m} au {a.date_fin:%d/%m} : {a.get_type_activite_display().lower()} « {a.libelle} ».")
    return res


def conflits_periode(f, debut, fin, exclure_affectation=None):
    """Pour une affectation bloquante : indisponibilités, autres affectations bloquantes et séances programmées sur la période."""
    res = conflits_hors_seances(f, debut, fin, exclure_affectation)
    for s in seances_de(f).filter(date__gte=debut, date__lte=fin)[:5]:
        res.append(f"{f.nom_complet} anime une séance le {s.date:%d/%m} ({s.session.formation.titre}).")
    return res


def disponibles(jour, heure_debut=None, heure_fin=None, competence=None, niveau_min=1, categorie=None):
    """Intervenants actifs, avec leurs conflits éventuels sur le créneau : disponibles d'abord, puis par niveau de compétence."""
    from dfir_formations.models import SeanceSession

    qs = FormateurDFIR.objects.filter(actif=True).select_related("user")
    if competence:
        qs = qs.filter(competences__competence_id=competence, competences__niveau__gte=niveau_min)
    if categorie:
        qs = qs.filter(categorie__in=[categorie, "FORMATEUR_EXPERT"])
    res = []
    for f in qs.distinct():
        conf = conflits_hors_seances(f, jour, jour)
        sq = seances_de(f).filter(date=jour)
        if heure_debut and heure_fin:
            sq = sq.filter(heure_debut__lt=heure_fin, heure_fin__gt=heure_debut)
        conf += [f"Séance {s.heure_debut:%H:%M}-{s.heure_fin:%H:%M} : {s.session.formation.titre}." for s in sq]
        niv = f.competences.filter(competence_id=competence).values_list("niveau", flat=True).first() if competence else None
        res.append({"id": f.pk, "nom": f.nom_complet, "type": f.type_intervenant, "categorie": f.get_categorie_display(), "specialite": f.specialite,
                    "niveau": niv, "disponible": not conf, "conflits": conf})
    return sorted(res, key=lambda r: (not r["disponible"], -(r["niveau"] or 0), r["nom"]))


# ---------------------------------------------------------------- Évaluations et statistiques
def statistiques(f, annee=None):
    from dfir_formations.models import InscriptionParticipant

    inter = interventions(f, annee)
    notes_part = InscriptionParticipant.objects.filter(session__formateur=f, note_formateur__isnull=False)
    if annee:
        notes_part = notes_part.filter(session__date_debut__year=annee)
    evals = f.evaluations.all()
    if annee:
        evals = evals.filter(created_at__year=annee)
    moy_resp = [e.moyenne for e in evals]
    return {
        "sessions": sum(1 for i in inter if i["type"] == "SESSION"),
        "autres_interventions": sum(1 for i in inter if i["type"] != "SESSION"),
        "heures_realisees": sum((i["heures_realisees"] for i in inter), D0),
        "note_participants": round(notes_part.aggregate(m=Avg("note_formateur"))["m"], 2) if notes_part.exists() else None,
        "nombre_avis_participants": notes_part.count(),
        "note_responsables": round(sum(moy_resp) / len(moy_resp), 2) if moy_resp else None,
        "nombre_evaluations": len(moy_resp),
    }


def valider_notes(data):
    for k in ("maitrise", "pedagogie", "fiabilite"):
        v = data.get(k)
        if v is None or not (1 <= int(v) <= 5):
            raise ValidationError({k: "Note de 1 à 5."})


# ---------------------------------------------------------------- Vacations (intervenants externes)
def _deja_facture(session=None, affectation=None, sauf=None):
    qs = LigneVacation.objects.exclude(vacation__statut="ANNULEE")
    if sauf:
        qs = qs.exclude(vacation=sauf)
    return qs.filter(session=session).exists() if session else qs.filter(affectation=affectation).exists()


@transaction.atomic
def preparer_vacation(f, debut, fin, user, objet=""):
    """Crée un état de vacations en brouillon à partir des séances émargées et des affectations réalisées de la période."""
    if f.type_intervenant != "EXTERNE":
        raise ValidationError({"detail": "Les vacations concernent les intervenants externes (rémunération des agents : règles à cadrer)."})
    if fin < debut:
        raise ValidationError({"detail": "Période invalide."})
    tarif = f.tarif_horaire or D0
    lignes = []
    par_session = {}
    for s in seances_de(f).filter(date__gte=debut, date__lte=fin).prefetch_related("emargements"):
        if s.emargements.all():
            par_session.setdefault(s.session, D0)
            par_session[s.session] += duree_h(s)
    for session, h in par_session.items():
        if not _deja_facture(session=session):
            lignes.append({"session": session, "libelle": f"Formation « {session.formation.titre} » ({session.code})", "heures": h, "tarif_horaire": tarif})
    for a in f.affectations.filter(statut="REALISEE", date_fin__gte=debut, date_fin__lte=fin, heures_realisees__gt=0):
        if not _deja_facture(affectation=a):
            lignes.append({"affectation": a, "libelle": f"{a.get_type_activite_display()} « {a.libelle} »", "heures": a.heures_realisees, "tarif_horaire": tarif})
    if not lignes:
        raise ValidationError({"detail": "Aucune heure réalisée et non encore payée sur la période (séances émargées, affectations réalisées)."})
    v = Vacation.objects.create(numero=_numero("VAC", Vacation), intervenant=f, periode_debut=debut, periode_fin=fin, cree_par=user,
                                objet=objet or f"Vacations de {f.nom_complet} du {debut:%d/%m/%Y} au {fin:%d/%m/%Y}")
    for l in lignes:
        LigneVacation.objects.create(vacation=v, **l)
    return v


@transaction.atomic
def transmettre_vacation(v, user, request=None):
    """Crée la demande de dépense (circuit DAAF) ; la soumet si possible, sinon la laisse en brouillon chez le demandeur."""
    from dfir_socle.services import direction_dfir
    from expenses import services as dep

    if v.statut != "BROUILLON":
        raise ValidationError({"detail": "Seule une vacation en brouillon peut être transmise."})
    lignes = list(v.lignes.all())
    if not lignes:
        raise ValidationError({"detail": "Vacation vide."})
    if any(l.tarif_horaire <= 0 or l.heures <= 0 for l in lignes):
        raise ValidationError({"detail": "Chaque ligne doit avoir des heures et un tarif horaire : le tarif convenu avec l'intervenant n'est pas renseigné."})
    for l in lignes:
        if (l.session_id and _deja_facture(session=l.session, sauf=v)) or (l.affectation_id and _deja_facture(affectation=l.affectation, sauf=v)):
            raise ValidationError({"detail": f"« {l.libelle} » figure déjà sur une autre vacation."})
    f = v.intervenant
    detail = "\n".join(f"- {l.libelle} : {l.heures} h x {l.tarif_horaire:,.0f} FCFA = {l.montant:,.0f} FCFA".replace(",", " ") for l in lignes)
    d = dep.creer_dossier(user, type_depense="PRESTATION", objet=f"Vacations DFIR - {f.nom_complet} ({v.numero})"[:255],
                          description=f"{v.objet}\n{detail}", justification=f"État de vacations {v.numero} établi par la DFIR (heures émargées).",
                          montant_estime=v.montant, fournisseur=f.tiers, direction=direction_dfir())
    message = "Demande de dépense soumise au circuit de validation DAAF."
    try:
        dep.soumettre(d, user, request)
    except ValidationError as e:
        detail_err = e.detail.get("detail") if isinstance(e.detail, dict) else e.detail
        message = f"Demande de dépense {d.numero} créée en brouillon ; soumission impossible : {detail_err}. La soumettre depuis « Mes demandes de dépenses »."
    v.statut, v.dossier_depense, v.transmise_par, v.transmise_le = "TRANSMISE", d, user, timezone.now()
    v.save(update_fields=["statut", "dossier_depense", "transmise_par", "transmise_le"])
    return v, message


# ---------------------------------------------------------------- Alertes et tableau de bord
def alertes():
    jour = timezone.localdate()
    res = []
    for q in QualificationIntervenant.objects.filter(intervenant__actif=True, date_expiration__isnull=False, date_expiration__lte=jour + timedelta(days=90)).select_related("intervenant__user"):
        expiree = q.date_expiration < jour
        res.append({"niveau": "critique" if expiree else "avertissement", "intervenant": q.intervenant_id, "nom": q.intervenant.nom_complet,
                    "message": f"{q.get_type_qualification_display()} « {q.intitule} » {'expirée' if expiree else 'expire'} le {q.date_expiration:%d/%m/%Y}."})
    for f in FormateurDFIR.objects.filter(actif=True, type_intervenant="EXTERNE").select_related("user"):
        if not f.tarif_horaire:
            res.append({"niveau": "avertissement", "intervenant": f.pk, "nom": f.nom_complet, "message": "Intervenant externe sans tarif horaire convenu."})
        if not f.tiers_id:
            res.append({"niveau": "info", "intervenant": f.pk, "nom": f.nom_complet, "message": "Pas de fiche fournisseur (tiers) : à créer par le Service financier pour le paiement."})
    return res


def _moyenne_participants(annee):
    from dfir_formations.models import InscriptionParticipant

    m = InscriptionParticipant.objects.filter(note_formateur__isnull=False, session__date_debut__year=annee).aggregate(m=Avg("note_formateur"))["m"]
    return round(m, 2) if m is not None else None


def tableau_de_bord(annee=None):
    annee = annee or timezone.localdate().year
    actifs = FormateurDFIR.objects.filter(actif=True)
    jour = timezone.localdate()
    heures = D0
    classement = []
    for f in actifs.select_related("user"):
        h = sum((i["heures_realisees"] for i in interventions(f, annee)), D0)
        heures += h
        classement.append({"id": f.pk, "nom": f.nom_complet, "type": f.type_intervenant, "heures": h})
    return {
        "annee": annee,
        "intervenants": actifs.count(),
        "internes": actifs.filter(type_intervenant="INTERNE").count(),
        "externes": actifs.filter(type_intervenant="EXTERNE").count(),
        "experts": actifs.filter(categorie__in=["EXPERT", "FORMATEUR_EXPERT"]).count(),
        "indisponibles_aujourdhui": actifs.filter(indisponibilites__date_debut__lte=jour, indisponibilites__date_fin__gte=jour).distinct().count(),
        "heures_realisees": heures,
        "classement": sorted(classement, key=lambda x: -x["heures"])[:8],
        "note_participants": _moyenne_participants(annee),
        "vacations": {"brouillon": Vacation.objects.filter(statut="BROUILLON").count(), "transmises": Vacation.objects.filter(statut="TRANSMISE", transmise_le__year=annee).count(),
                      "montant_transmis": sum((v.montant for v in Vacation.objects.filter(statut="TRANSMISE", transmise_le__year=annee).prefetch_related("lignes")), D0)},
        "affectations_en_cours": AffectationIntervenant.objects.filter(statut="PREVUE", date_debut__lte=jour, date_fin__gte=jour).count(),
        "alertes": alertes(),
    }
