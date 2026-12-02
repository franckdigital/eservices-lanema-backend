"""Moteur de circuits de validation : qualification des approbateurs,
délégations, démarrage et décision des instances, notifications."""
from decimal import Decimal

from django.contrib.auth.models import User
from django.db import transaction
from django.dispatch import Signal
from django.utils import timezone

from core.direction_access import DIRECTION_CODE_MAP
from .audit import journaliser
from .models import ActionValidation, Delegation, InstanceValidation

validation_terminee = Signal()  # envoyé avec instance=<InstanceValidation>

ROLES_RESP_FINANCIER = ("DIRECTEUR", "SOUS_DIRECTEUR", "CHEF_SERVICE")


class ValidationError(Exception):
    """Erreur métier du moteur (traduite en HTTP 400/403 par la vue)."""

    def __init__(self, message, status=400):
        super().__init__(message)
        self.status = status


def _noms_direction(code):
    return [nom for nom, c in DIRECTION_CODE_MAP.items() if c == code]


def _profile(user):
    return getattr(user, "profile", None)


# Fonctions métier déclarées par les modules (ex. DFIR) : code -> (est_titulaire(user) -> bool, titulaires() -> iterable d'utilisateurs).
RESOLVEURS_FONCTION = {}


def enregistrer_fonction(code, est_titulaire, titulaires_fn):
    RESOLVEURS_FONCTION[code] = (est_titulaire, titulaires_fn)


def est_qualifie(user, approbateur, demandeur=None, fonction=""):
    """Vrai si `user` exerce, par sa fonction, le rôle d'approbateur demandé."""
    if not user or not user.is_active:
        return False
    p = _profile(user)
    if not p:
        return False
    if approbateur == "DAAF":
        return bool(p.role == "DIRECTEUR" and p.direction_id and DIRECTION_CODE_MAP.get(p.direction.nom) == "DAAF")
    if approbateur == "RESP_FINANCIER":
        return bool(p.role in ROLES_RESP_FINANCIER and p.direction_id and DIRECTION_CODE_MAP.get(p.direction.nom) == "DAAF_SF")
    if approbateur == "AGENT_COMPTABLE":
        return bool(p.role == "DIRECTEUR" and p.direction_id and DIRECTION_CODE_MAP.get(p.direction.nom) == "AC")
    if approbateur == "DG":
        return p.role == "DIRECTEUR" and bool(p.direction_generale_id)
    if approbateur == "SUPERIEUR":
        return user in superieurs_de(demandeur) if demandeur else False
    if approbateur == "FONCTION":
        r = RESOLVEURS_FONCTION.get(fonction)
        return bool(r and r[0](user))
    return False


def superieurs_de(demandeur):
    """Supérieur direct explicite ; à défaut, chef du service, sinon sous-directeur,
    sinon directeur du rattachement du demandeur."""
    p = _profile(demandeur)
    if not p:
        return []
    if p.superieur_direct_id:
        return [p.superieur_direct]
    q = User.objects.filter(is_active=True).exclude(pk=demandeur.pk)
    if p.service_id:
        res = list(q.filter(profile__service_id=p.service_id, profile__role="CHEF_SERVICE"))
        if res:
            return res
    if p.sous_direction_id:
        res = list(q.filter(profile__sous_direction_id=p.sous_direction_id, profile__role="SOUS_DIRECTEUR"))
        if res:
            return res
    if p.direction_id:
        return list(q.filter(profile__direction_id=p.direction_id, profile__role="DIRECTEUR"))
    return []


def titulaires(approbateur, demandeur=None, fonction=""):
    """Utilisateurs qualifiés pour l'approbateur donné."""
    if approbateur == "SUPERIEUR":
        return superieurs_de(demandeur) if demandeur else []
    if approbateur in ("DAAF", "AGENT_COMPTABLE"):
        code = "DAAF" if approbateur == "DAAF" else "AC"
        return list(User.objects.filter(is_active=True, profile__role="DIRECTEUR", profile__direction__nom__in=_noms_direction(code)))
    if approbateur == "RESP_FINANCIER":
        return list(User.objects.filter(is_active=True, profile__role__in=ROLES_RESP_FINANCIER, profile__direction__nom__in=_noms_direction("DAAF_SF")))
    if approbateur == "DG":
        return list(User.objects.filter(is_active=True, profile__role="DIRECTEUR", profile__direction_generale__isnull=False))
    if approbateur == "FONCTION":
        r = RESOLVEURS_FONCTION.get(fonction)
        return [u for u in (r[1]() if r else []) if u.is_active]
    return []


def _delegations_actives(circuit, jour):
    return [d for d in Delegation.objects.filter(revoquee=False, date_debut__lte=jour, date_fin__gte=jour).select_related("delegant", "delegataire")
            if d.circuit_id is None or d.circuit_id == circuit.id]


def delegataires(etape, demandeur=None, jour=None):
    """Délégataires actuels des titulaires de l'étape (non transitif)."""
    if not etape.delegable:
        return []
    jour = jour or timezone.localdate()
    tit = {u.pk for u in titulaires(etape.approbateur, demandeur, etape.fonction)}
    return [d.delegataire for d in _delegations_actives(etape.circuit, jour) if d.delegant_id in tit and d.delegataire.is_active]


def etape_courante(instance):
    faites = set(instance.actions.filter(decision="APPROUVE").values_list("etape_id", flat=True))
    for e in instance.circuit.etapes_pour(instance.montant):
        if e.pk not in faites:
            return e
    return None


def peut_decider(user, instance):
    """Retourne (autorise, delegant_ou_None). Le demandeur ne valide jamais sa propre demande."""
    if instance.statut != "EN_COURS" or user.pk == instance.demandeur_id:
        return False, None
    e = etape_courante(instance)
    if e is None:
        return False, None
    if est_qualifie(user, e.approbateur, instance.demandeur, e.fonction):
        return True, None
    if e.delegable:
        jour = timezone.localdate()
        for d in _delegations_actives(instance.circuit, jour):
            if d.delegataire_id == user.pk and d.delegant_id != instance.demandeur_id and est_qualifie(d.delegant, e.approbateur, instance.demandeur, e.fonction):
                return True, d.delegant
    if user.is_superuser:
        return True, None
    return False, None


def a_valider_par(user):
    """Instances en cours dont l'étape courante peut être décidée par `user`."""
    res = []
    for inst in InstanceValidation.objects.filter(statut="EN_COURS").select_related("circuit", "demandeur"):
        ok, _ = peut_decider(user, inst)
        if ok:
            res.append(inst)
    return res


def notifier(user, titre, message, lien="/daaf/validations"):
    try:
        from core.models import Notification

        Notification.objects.create(user=user, type_notif="nouvelle_demande", contenu=f"{titre} - {message}", message=message, lien=lien)
    except Exception:  # pragma: no cover - une notification ne bloque jamais
        pass


def _notifier_etape(instance):
    e = etape_courante(instance)
    if e is None:
        return
    dest = {u.pk: u for u in titulaires(e.approbateur, instance.demandeur, e.fonction)}
    for u in delegataires(e, instance.demandeur):
        dest[u.pk] = u
    dest.pop(instance.demandeur_id, None)
    for u in dest.values():
        notifier(u, f"Validation requise : {instance.libelle or instance.circuit.libelle}",
                 f"{instance.circuit.libelle} - {instance.objet_ref or ''} - {instance.montant} {instance.devise} - étape : {e.libelle}")


@transaction.atomic
def demarrer(circuit, *, objet_type, objet_id=None, objet_ref="", libelle="", montant=0, devise="XOF", demandeur, request=None):
    if not circuit.actif:
        raise ValidationError("Ce circuit de validation est désactivé.")
    montant = Decimal(str(montant or 0))
    inst = InstanceValidation.objects.create(
        circuit=circuit, objet_type=objet_type, objet_id=objet_id, objet_ref=objet_ref, libelle=libelle,
        montant=montant, devise=devise, demandeur=demandeur,
    )
    journaliser(request, "CREATE", inst, user=demandeur, changements={"circuit": circuit.code, "montant": str(montant)})
    if etape_courante(inst) is None:  # aucune étape applicable pour ce montant
        _terminer(inst, "APPROUVEE", request)
    else:
        _notifier_etape(inst)
    return inst


def _terminer(inst, statut, request):
    inst.statut = statut
    inst.termine_le = timezone.now()
    inst.save(update_fields=["statut", "termine_le"])
    libelle = "approuvée" if statut == "APPROUVEE" else "rejetée"
    notifier(inst.demandeur, f"Demande {libelle}", f"{inst.circuit.libelle} - {inst.objet_ref or inst.libelle}", lien="/daaf/validations")
    validation_terminee.send(sender=InstanceValidation, instance=inst)


@transaction.atomic
def decider(instance, user, decision, commentaire="", request=None):
    if decision not in ("APPROUVE", "REJETE"):
        raise ValidationError("Décision invalide.")
    if decision == "REJETE" and not (commentaire or "").strip():
        raise ValidationError("Un commentaire est obligatoire pour rejeter.")
    instance = InstanceValidation.objects.select_for_update().get(pk=instance.pk)
    if instance.statut != "EN_COURS":
        raise ValidationError("Cette demande est déjà clôturée.")
    ok, delegant = peut_decider(user, instance)
    if not ok:
        raise ValidationError("Vous n'êtes pas habilité à valider cette étape.", status=403)
    etape = etape_courante(instance)
    ActionValidation.objects.create(instance=instance, etape=etape, acteur=user, au_titre_de=delegant, decision=decision, commentaire=commentaire or "")
    journaliser(request, "VALIDATE" if decision == "APPROUVE" else "REJECT", instance, user=user,
                changements={"etape": etape.libelle, "au_titre_de": delegant.username if delegant else None, "commentaire": commentaire})
    if decision == "REJETE":
        _terminer(instance, "REJETEE", request)
    elif etape_courante(instance) is None:
        _terminer(instance, "APPROUVEE", request)
    else:
        _notifier_etape(instance)
    return instance


def debut_etape_courante(instance):
    """Date de début de l'étape courante : dernière approbation, sinon création de la demande."""
    derniere = instance.actions.filter(decision="APPROUVE").order_by("-created_at").values_list("created_at", flat=True).first()
    return derniere or instance.created_at


def en_retard(qs=None, maintenant=None):
    """Instances en cours dont l'étape courante dépasse son délai de traitement : [(instance, etape, jours_de_retard)]."""
    maintenant = maintenant or timezone.now()
    res = []
    for inst in (qs if qs is not None else InstanceValidation.objects.filter(statut="EN_COURS")).select_related("circuit", "demandeur"):
        e = etape_courante(inst)
        if e is None or not e.delai_jours:
            continue
        ecoule = (maintenant - debut_etape_courante(inst)).days
        if ecoule > e.delai_jours:
            res.append((inst, e, ecoule - e.delai_jours))
    return res
