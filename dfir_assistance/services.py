"""Lot 6 DFIR - Assistance technique : demandes, missions (ordre de mission et rapport validés), diagnostics, plans d'amélioration,
enquête de satisfaction. Les experts sont des affectations du Lot 3 (conflits et vacations) ; les frais de mission passent par
une demande de dépense DAAF ; la facturation viendra des devis et titres de recettes (Lot 10)."""
from decimal import Decimal

from django.conf import settings
from django.core.mail import send_mail
from django.db import transaction
from django.utils import timezone
from rest_framework.exceptions import ValidationError

from .models import DemandeAssistance, EnqueteSatisfaction, MissionAssistance

OBJ_DEMANDE, OBJ_OM, OBJ_RAPPORT = "dfir_assistance.DemandeAssistance", "dfir_assistance.OrdreMission", "dfir_assistance.RapportMission"


def _numero(prefixe, modele, champ="numero"):
    base = f"{prefixe}-{timezone.localdate().year}-"
    n = modele.objects.filter(**{f"{champ}__startswith": base}).count() + 1
    while modele.objects.filter(**{champ: f"{base}{n:04d}"}).exists():
        n += 1
    return f"{base}{n:04d}"


def _demarrer(code, objet_type, obj, ref, libelle, user, request):
    from workflow import engine
    from workflow.models import CircuitValidation

    c = CircuitValidation.objects.filter(code=code).first()
    if c is None:
        raise ValidationError({"detail": f"Circuit {code} absent : lancer setup_dfir_lot1."})
    try:
        return engine.demarrer(c, objet_type=objet_type, objet_id=obj.pk, objet_ref=ref, libelle=libelle, demandeur=user, request=request)
    except engine.ValidationError as e:
        raise ValidationError({"detail": str(e)})


def _motif_rejet(instance):
    a = instance.actions.filter(decision="REJETE").order_by("-created_at").first()
    return a.commentaire if a else ""


# ---------------------------------------------------------------- Demandes
def creer_demande(data, user):
    return DemandeAssistance.objects.create(**data, numero=_numero("DA", DemandeAssistance), cree_par=user)


@transaction.atomic
def soumettre_demande(d, user, request=None):
    if d.statut != "BROUILLON":
        raise ValidationError({"detail": "Seule une demande en brouillon peut être soumise."})
    inst = _demarrer("DFIR_DEMANDE_ASSISTANCE", OBJ_DEMANDE, d, d.numero, f"Assistance technique : {d.objet}", user, request)
    d.instance_validation, d.statut = inst, "EN_VALIDATION"
    d.save(update_fields=["instance_validation", "statut", "updated_at"])
    if inst.statut != "EN_COURS":
        appliquer_decision(inst)
    return d


@transaction.atomic
def ouvrir_mission(d, user, data=None):
    data = data or {}
    if d.statut != "VALIDEE":
        raise ValidationError({"detail": "La demande doit être validée avant l'ouverture de la mission."})
    m = MissionAssistance.objects.create(reference=_numero("MA", MissionAssistance, "reference"), entreprise=d.entreprise, contact=d.contact, demande=d, statut="PREPARATION",
                                         objet=d.objet, objectifs=data.get("objectifs") or d.besoin, lieu=data.get("lieu") or d.lieu,
                                         date_debut_prevue=data.get("date_debut_prevue"), date_fin_prevue=data.get("date_fin_prevue"),
                                         chef_mission=d.expert_propose, cree_par=user)
    d.statut = "MISSION"
    d.save(update_fields=["statut", "updated_at"])
    return m


# ---------------------------------------------------------------- Experts de la mission (affectations du Lot 3)
@transaction.atomic
def ajouter_expert(m, intervenant, role, heures, user):
    from dfir_formateurs.models import AffectationIntervenant
    from dfir_formateurs.services import conflits_periode

    if m.statut in ("TERMINEE", "ANNULEE"):
        raise ValidationError({"detail": "Mission close."})
    if not (m.date_debut_prevue and m.date_fin_prevue):
        raise ValidationError({"detail": "Renseigner d'abord les dates prévues de la mission."})
    if m.experts.filter(intervenant=intervenant).exclude(statut="ANNULEE").exists():
        raise ValidationError({"detail": f"{intervenant.nom_complet} est déjà affecté(e) à cette mission."})
    conf = conflits_periode(intervenant, m.date_debut_prevue, m.date_fin_prevue)
    if conf:
        raise ValidationError({"detail": " ".join(conf[:4])})
    return AffectationIntervenant.objects.create(intervenant=intervenant, mission=m, type_activite="MISSION", libelle=m.objet or f"Mission {m.reference}",
                                                 reference=m.reference, role=role or "EXPERT", date_debut=m.date_debut_prevue, date_fin=m.date_fin_prevue,
                                                 bloquant=True, heures_prevues=Decimal(str(heures or 0)), cree_par=user)


def _synchroniser_affectations(m):
    """Les dates des affectations suivent celles de la mission."""
    if m.date_debut_prevue and m.date_fin_prevue:
        m.experts.exclude(statut__in=("ANNULEE", "REALISEE")).update(date_debut=m.date_debut_prevue, date_fin=m.date_fin_prevue)


def est_expert_de(user, m):
    f = getattr(user, "formateur_dfir", None)
    return bool(f and (m.chef_mission_id == f.pk or m.experts.filter(intervenant=f).exclude(statut="ANNULEE").exists()))


# ---------------------------------------------------------------- Ordre de mission
@transaction.atomic
def soumettre_om(m, user, request=None):
    if m.statut != "PREPARATION":
        raise ValidationError({"detail": "Ordre de mission déjà soumis ou mission avancée."})
    manquants = [lib for lib, ok in (("dates prévues", m.date_debut_prevue and m.date_fin_prevue), ("objectifs", m.objectifs.strip()), ("lieu", m.lieu.strip()),
                                     ("au moins un expert", m.experts.exclude(statut="ANNULEE").exists())) if not ok]
    if manquants:
        raise ValidationError({"detail": "Ordre de mission incomplet : " + ", ".join(manquants) + "."})
    if not m.numero_om:
        m.numero_om = _numero("OM-DFIR", MissionAssistance, "numero_om")
    inst = _demarrer("DFIR_MISSION", OBJ_OM, m, m.numero_om, f"Ordre de mission : {m.objet} ({m.entreprise.nom})", user, request)
    m.instance_om, m.statut, m.motif = inst, "OM_VALIDATION", ""
    m.save(update_fields=["numero_om", "instance_om", "statut", "motif"])
    if inst.statut != "EN_COURS":
        appliquer_decision(inst)
    return m


def demarrer_mission(m):
    if m.statut != "PLANIFIEE":
        raise ValidationError({"detail": "La mission démarre une fois l'ordre de mission validé."})
    m.statut, m.date_debut = "EN_COURS", timezone.now()
    m.save(update_fields=["statut", "date_debut"])
    return m


def fin_terrain(m):
    if m.statut != "EN_COURS":
        raise ValidationError({"detail": "Mission non en cours."})
    if not m.compte_rendu.strip():
        raise ValidationError({"compte_rendu": "Rédiger le compte rendu de mission avant de passer au rapport."})
    m.statut = "RAPPORT"
    m.save(update_fields=["statut"])
    return m


@transaction.atomic
def soumettre_rapport(m, user, request=None):
    if m.statut != "RAPPORT":
        raise ValidationError({"detail": "Le rapport se soumet après le travail de terrain."})
    if not (m.rapport_final or m.synthese_rapport.strip()):
        raise ValidationError({"detail": "Joindre le rapport final ou en saisir la synthèse."})
    inst = _demarrer("DFIR_RAPPORT", OBJ_RAPPORT, m, m.reference, f"Rapport de mission : {m.objet} ({m.entreprise.nom})", user, request)
    m.instance_rapport, m.statut, m.motif = inst, "RAPPORT_VALIDATION", ""
    m.save(update_fields=["instance_rapport", "statut", "motif"])
    if inst.statut != "EN_COURS":
        appliquer_decision(inst)
    return m


@transaction.atomic
def cloturer(m):
    """Rapport validé : mission terminée, heures des experts réalisées (à ajuster si besoin), enquête de satisfaction créée."""
    m.statut, m.date_fin = "TERMINEE", timezone.now()
    m.diagnostic_realise = m.diagnostics.exists()
    m.plan_amelioration_elabore = m.actions.exists()
    m.save(update_fields=["statut", "date_fin", "diagnostic_realise", "plan_amelioration_elabore"])
    for a in m.experts.filter(statut="PREVUE"):
        a.statut = "REALISEE"
        a.heures_realisees = a.heures_realisees or a.heures_prevues
        a.save(update_fields=["statut", "heures_realisees"])
    dest = (m.contact.email if m.contact_id else "") or m.entreprise.email
    EnqueteSatisfaction.objects.get_or_create(mission=m, defaults={"destinataire": dest})
    return m


def appliquer_decision(instance):
    if instance.objet_type == OBJ_DEMANDE:
        d = DemandeAssistance.objects.filter(pk=instance.objet_id, statut="EN_VALIDATION").first()
        if d:
            d.statut = "VALIDEE" if instance.statut == "APPROUVEE" else "REJETEE"
            d.motif = "" if d.statut == "VALIDEE" else _motif_rejet(instance)
            d.save(update_fields=["statut", "motif", "updated_at"])
    elif instance.objet_type == OBJ_OM:
        m = MissionAssistance.objects.filter(pk=instance.objet_id, statut="OM_VALIDATION").first()
        if m:
            m.statut = "PLANIFIEE" if instance.statut == "APPROUVEE" else "PREPARATION"
            m.motif = "" if instance.statut == "APPROUVEE" else f"Ordre de mission rejeté : {_motif_rejet(instance)}"
            m.save(update_fields=["statut", "motif"])
    elif instance.objet_type == OBJ_RAPPORT:
        m = MissionAssistance.objects.filter(pk=instance.objet_id, statut="RAPPORT_VALIDATION").first()
        if m:
            if instance.statut == "APPROUVEE":
                cloturer(m)
            else:
                m.statut, m.motif = "RAPPORT", f"Rapport à reprendre : {_motif_rejet(instance)}"
                m.save(update_fields=["statut", "motif"])


@transaction.atomic
def annuler_mission(m, motif):
    if m.statut in ("TERMINEE", "ANNULEE"):
        raise ValidationError({"detail": "Mission déjà close."})
    if m.statut in ("EN_COURS", "RAPPORT", "RAPPORT_VALIDATION"):
        raise ValidationError({"detail": "Mission commencée : la terminer (rapport) plutôt que l'annuler."})
    if not (motif or "").strip():
        raise ValidationError({"motif": "Motif obligatoire."})
    m.statut, m.motif = "ANNULEE", motif
    m.save(update_fields=["statut", "motif"])
    m.experts.filter(statut="PREVUE").update(statut="ANNULEE")
    return m


# ---------------------------------------------------------------- Frais de mission (DAAF)
@transaction.atomic
def demander_frais(m, user, montant, detail, request=None):
    from dfir_socle.services import direction_dfir
    from expenses import services as dep

    if m.statut not in ("PLANIFIEE", "EN_COURS"):
        raise ValidationError({"detail": "Les frais se demandent une fois l'ordre de mission validé."})
    if m.dossier_frais_id and m.dossier_frais.statut not in ("ANNULE", "REJETE"):
        raise ValidationError({"detail": f"Une demande de frais existe déjà ({m.dossier_frais.numero})."})
    montant = Decimal(str(montant or 0))
    if montant <= 0:
        raise ValidationError({"montant": "Montant estimé obligatoire (transport, hébergement, indemnités selon le barème en vigueur)."})
    d = dep.creer_dossier(user, type_depense="MISSION", objet=f"Frais de mission DFIR {m.numero_om} - {m.entreprise.nom}"[:255],
                          description=f"{m.objet}\nLieu : {m.lieu}\nDu {m.date_debut_prevue:%d/%m/%Y} au {m.date_fin_prevue:%d/%m/%Y}\nExperts : "
                                      + ", ".join(a.intervenant.nom_complet for a in m.experts.exclude(statut="ANNULEE").select_related("intervenant__user"))
                                      + (f"\n{detail}" if detail else ""),
                          justification=f"Ordre de mission {m.numero_om} validé.", montant_estime=montant, direction=direction_dfir())
    message = "Demande de frais soumise au circuit de validation DAAF."
    try:
        dep.soumettre(d, user, request)
    except ValidationError as e:
        err = e.detail.get("detail") if isinstance(e.detail, dict) else e.detail
        message = f"Demande {d.numero} créée en brouillon ; soumission impossible : {err}. La soumettre depuis « Mes demandes de dépenses »."
    m.dossier_frais = d
    m.save(update_fields=["dossier_frais"])
    return m, message


# ---------------------------------------------------------------- Enquête de satisfaction
def envoyer_enquete(m):
    e = getattr(m, "enquete", None)
    if e is None:
        raise ValidationError({"detail": "L'enquête est créée à la clôture de la mission."})
    if e.repondu_le:
        raise ValidationError({"detail": "L'entreprise a déjà répondu."})
    if not e.destinataire:
        raise ValidationError({"detail": "Aucune adresse e-mail pour le contact de l'entreprise."})
    lien = f"{getattr(settings, 'FRONTEND_BASE_URL', '')}/dfir/assistance/satisfaction/{e.token}"
    send_mail(subject=f"Votre avis sur la mission {m.reference} du LANEMA",
              message=(f"Bonjour,\n\nLa mission « {m.objet} » réalisée par la DFIR du LANEMA est terminée. Merci de prendre deux minutes pour nous donner votre avis :\n{lien}\n\n"
                       "La Direction de la Formation, de l'Innovation et de la Recherche - LANEMA"),
              from_email=getattr(settings, "DEFAULT_FROM_EMAIL", None), recipient_list=[e.destinataire], fail_silently=True)
    e.envoyee_le = timezone.now()
    e.save(update_fields=["envoyee_le"])
    return e


def repondre_enquete(e, data):
    if e.repondu_le:
        raise ValidationError({"detail": "Cette enquête a déjà été complétée. Merci !"})
    notes = {}
    for k in ("note_qualite", "note_delais", "note_expertise", "note_globale"):
        try:
            v = int(data.get(k))
        except (TypeError, ValueError):
            raise ValidationError({"detail": "Merci de renseigner toutes les notes (1 à 5)."})
        if not 1 <= v <= 5:
            raise ValidationError({"detail": "Les notes vont de 1 à 5."})
        notes[k] = v
    for k, v in notes.items():
        setattr(e, k, v)
    r = data.get("recommanderait")
    e.recommanderait = None if r in (None, "") else bool(r) if isinstance(r, bool) else str(r).lower() in ("1", "true", "oui")
    e.commentaire = (data.get("commentaire") or "")[:3000]
    e.repondu_le = timezone.now()
    e.save()
    MissionAssistance.objects.filter(pk=e.mission_id).update(satisfaction=notes["note_globale"])
    return e


# ---------------------------------------------------------------- Tableau de bord
def tableau_de_bord(annee=None):
    from django.db.models import Avg

    from .models import ActionAmelioration

    annee = annee or timezone.localdate().year
    missions = MissionAssistance.objects.filter(date_demande__year=annee)
    jour = timezone.localdate()
    term = missions.filter(statut="TERMINEE", date_fin__isnull=False)
    delais = [(x.date_fin - x.date_demande).days for x in term]
    actions = ActionAmelioration.objects.filter(mission__in=missions)
    return {
        "annee": annee,
        "demandes": {s: DemandeAssistance.objects.filter(statut=s).count() for s, _ in DemandeAssistance.STATUTS},
        "missions": {s: missions.filter(statut=s).count() for s, _ in MissionAssistance.STATUT_CHOICES},
        "entreprises": missions.values("entreprise").distinct().count(),
        "satisfaction": round(missions.filter(satisfaction__isnull=False).aggregate(m=Avg("satisfaction"))["m"], 2) if missions.filter(satisfaction__isnull=False).exists() else None,
        "delai_moyen_jours": round(sum(delais) / len(delais), 1) if delais else None,
        "actions": {"total": actions.count(), "realisees": actions.filter(statut="REALISEE").count(),
                    "en_retard": actions.filter(statut__in=("A_FAIRE", "EN_COURS"), echeance__lt=jour).count()},
        "a_traiter": {
            "demandes_validees": DemandeAssistance.objects.filter(statut="VALIDEE").count(),
            "missions_a_preparer": MissionAssistance.objects.filter(statut="PREPARATION").count(),
            "missions_a_demarrer": MissionAssistance.objects.filter(statut="PLANIFIEE", date_debut_prevue__lte=jour).count(),
            "rapports_en_attente": MissionAssistance.objects.filter(statut="RAPPORT").count(),
            "enquetes_non_envoyees": EnqueteSatisfaction.objects.filter(envoyee_le__isnull=True, repondu_le__isnull=True).count(),
        },
        "prochaines": [{"id": x.pk, "reference": x.reference, "objet": x.objet, "entreprise": x.entreprise.nom, "debut": x.date_debut_prevue, "fin": x.date_fin_prevue,
                        "statut": x.get_statut_display(), "lieu": x.lieu}
                       for x in MissionAssistance.objects.filter(statut__in=("PLANIFIEE", "OM_VALIDATION", "EN_COURS"), date_fin_prevue__gte=jour)
                       .select_related("entreprise").order_by("date_debut_prevue")[:6]],
    }
