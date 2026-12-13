"""Règles du circuit des résultats : registre, demandes de complément, validation (technicien, chef de service, sous-directeur), envoi au client."""
from datetime import datetime, time

from django.db import transaction
from django.db.models import Q
from django.utils import timezone
from rest_framework.exceptions import PermissionDenied, ValidationError

from clients.permissions_catalog import user_has_permission
from notifications.models import creer_notification, notifier_utilisateurs_par_role
from qualite.models import CompteurSequence, FETLaboratoire

from .models import DemandeComplement, EntreeRegistre, EtapeValidation, ValidationResultats

MESSAGE_SIGNATURE = "Ajoutez votre signature scannée dans « Mon profil » avant de signer un document d'analyse."


def _err(message, champ="detail"):
    return ValidationError({champ: message})


def _nom(u):
    return (u.get_full_name() or u.username) if u else ""


def signature(user):
    """Image de la signature scannée de l'agent (ClientProfile.signature_image), ou None."""
    profil = getattr(user, "client_profile", None)
    img = getattr(profil, "signature_image", None)
    return img if img else None


def _exiger_signature(user):
    if signature(user) is None:
        raise _err(MESSAGE_SIGNATURE, "signature")


def _exiger(user, code, message):
    if not user_has_permission(user, code):
        raise PermissionDenied(message)


# ---------------------------------------------------------------- Registre du laboratoire
def _client(fiche):
    d = fiche.demande
    profil = getattr(d.client, "client_profile", None)
    contact = " · ".join(x for x in (getattr(profil, "telephone", "") or "", d.client.email or "") if x)
    return (getattr(profil, "raison_sociale", "") or d.client.get_full_name() or d.client.username), (getattr(profil, "code_client", "") or ""), contact


def _echantillons(fiche, service):
    out = []
    for e in fiche.echantillons.filter(laboratoires=service).order_by("id"):
        out.append({"id": e.pk, "code": e.code_echantillon, "designation": e.designation, "quantite": e.quantite, "parametres": e.parametres, "numero_lot": e.numero_lot,
                    "lieu_prelevement": e.lieu_prelevement, "prelevement_par": e.prelevement_par,
                    "date_prelevement": (e.date_heure_prelevement or e.date_prelevement).isoformat() if (e.date_heure_prelevement or e.date_prelevement) else None,
                    "etat": e.etat, "analyses": [a.libelle for a in e.analyses.exclude(statut="ANNULEE")]})
    return out


@transaction.atomic
def enregistrer_entree(suivi, user):
    """Crée (une fois) l'entrée du registre et le dossier de validation quand le service réceptionne la FET."""
    fiche, service = suivi.fiche, suivi.laboratoire
    entree = getattr(suivi, "registre", None) if EntreeRegistre.objects.filter(suivi=suivi).exists() else None
    if entree is None:
        annee = timezone.localdate().year
        rs, code, contact = _client(fiche)
        entree = EntreeRegistre.objects.create(
            numero=f"REG-{service.code}-{annee}-{CompteurSequence.suivant(f'REG-{service.code}-{annee}'):04d}", suivi=suivi, fiche=fiche, service=service,
            date_entree=suivi.date_reception or timezone.now(), receptionne_par=user, client_raison_sociale=rs[:255], code_client=code[:40], client_contact=contact[:255],
            demande_numero=getattr(fiche.demande, "numero", "")[:60], nature_objet=fiche.get_nature_objet_display()[:120], delai_realisation=fiche.delai_realisation[:255],
            echantillons=_echantillons(fiche, service), acceptation=suivi.acceptation, reserves=suivi.reserves)
    ValidationResultats.objects.get_or_create(suivi=suivi)
    return entree


def actualiser_entree(entree):
    """Reprend les informations de la FET après une correction de la réception (la date et le numéro d'entrée ne changent pas)."""
    rs, code, contact = _client(entree.fiche)
    entree.client_raison_sociale, entree.code_client, entree.client_contact = rs[:255], code[:40], contact[:255]
    entree.echantillons = _echantillons(entree.fiche, entree.service)
    entree.acceptation, entree.reserves = entree.suivi.acceptation, entree.suivi.reserves
    entree.delai_realisation = entree.fiche.delai_realisation[:255]
    entree.save()
    return entree


# ---------------------------------------------------------------- Demandes de complément (laboratoire -> réception)
@transaction.atomic
def demander_complement(user, fiche, data):
    _exiger(user, "essais.manage", "Seul le personnel du laboratoire peut adresser une demande à la réception.")
    objet, message = (data.get("objet") or "").strip(), (data.get("message") or "").strip()
    if not objet or not message:
        raise _err("Indiquez l'objet et le détail de la demande.")
    annee = timezone.localdate().year
    d = DemandeComplement.objects.create(numero=f"DC-{annee}-{CompteurSequence.suivant(f'DC-{annee}'):04d}", fiche=fiche, service_id=data.get("service") or None,
                                         echantillon_id=data.get("echantillon") or None, type_demande=data.get("type_demande") if data.get("type_demande") in dict(DemandeComplement.TYPES) else "COMPLEMENT",
                                         objet=objet[:255], message=message, demandee_par=user)
    notifier_utilisateurs_par_role("RECEPTION", titre=f"Laboratoire : {d.get_type_demande_display().lower()} sur la FET {fiche.numero}", message=f"{objet} - {message[:200]}",
                                   type_notification="ALERTE", priorite="HAUTE", lien="/app/circuit#complements")
    return d


def repondre_complement(d, user, reponse, fet_corrigee=False):
    if not (user_has_permission(user, "echantillons.manage") or user_has_permission(user, "rapports.editer")):
        raise PermissionDenied("Seule la réception répond aux demandes du laboratoire.")
    if d.statut == "CLOTUREE":
        raise _err("Cette demande est clôturée.")
    if not (reponse or "").strip():
        raise _err("Indiquez la réponse ou la correction apportée.", "reponse")
    d.reponse, d.statut, d.repondue_par, d.repondue_le = reponse.strip(), "REPONDUE", user, timezone.now()
    d.save()
    if fet_corrigee:
        for e in EntreeRegistre.objects.filter(fiche=d.fiche):
            actualiser_entree(e)
    if d.demandee_par_id:
        creer_notification(user=d.demandee_par, titre=f"Réponse de la réception : {d.numero}", message=f"{d.objet} - {reponse[:200]}", type_notification="INFO", lien="/app/circuit#complements")
    return d


def cloturer_complement(d, user):
    if d.statut == "CLOTUREE":
        raise _err("Déjà clôturée.")
    if d.statut != "REPONDUE":
        raise _err("La réception n'a pas encore répondu.")
    d.statut, d.cloturee_par, d.cloturee_le = "CLOTUREE", user, timezone.now()
    d.save()
    return d


# ---------------------------------------------------------------- Préparation et validation des résultats
def preparation(v):
    """État de préparation du dossier d'un service : fiches de traitement, transcription vérifiée, résultats, demandes en attente."""
    from labo_rapports.models import Releve

    suivi = v.suivi
    # Service doté d'un rapport en grille (ex. LEE) : un relevé finalisé (transcription vérifiée, résultats saisis) vaut préparation de l'échantillon
    releve = Releve.objects.filter(suivi=suivi, statut="FINALISE").first()
    cols = {c.echantillon_id: c for c in releve.colonnes.all()} if releve else {}
    lignes_releve = list(releve.lignes.all()) if releve else []
    lignes = []
    for e in suivi.fiche.echantillons.filter(laboratoires=suivi.laboratoire).prefetch_related("fiches_traitement").order_by("id"):
        t = next((x for x in e.fiches_traitement.all()), None)
        nb_res = e.resultats.filter(laboratoire=suivi.laboratoire).count()
        col = cols.get(e.pk)
        par_releve = bool(col and any(l.valeurs.get(str(col.pk), {}).get("valeur") not in (None, "") for l in lignes_releve))
        lignes.append({"echantillon": e.code_echantillon, "designation": e.designation, "traitement": t.pk if t else None, "traitement_numero": t.numero if t else None,
                       "traitement_soumis": bool(t and t.statut == "SOUMISE") or par_releve, "transcription": bool(t and t.transcription_verifiee_le) or par_releve,
                       "nb_resultats": nb_res, "releve": releve.pk if releve else None,
                       "pret": bool(nb_res and (par_releve or (t and t.statut == "SOUMISE" and t.transcription_verifiee_le)))})
    ouvertes = DemandeComplement.objects.filter(fiche=suivi.fiche).filter(Q(service=suivi.laboratoire) | Q(service__isnull=True)).exclude(statut="CLOTUREE").count()
    return {"echantillons": lignes, "demandes_ouvertes": ouvertes, "pret": bool(lignes) and all(x["pret"] for x in lignes) and not ouvertes}


def _etape(v, action, user, commentaire=""):
    EtapeValidation.objects.create(validation=v, action=action, auteur=user, commentaire=commentaire or "")


@transaction.atomic
def soumettre(v, user, commentaire=""):
    _exiger(user, "essais.manage", "Seul le personnel du laboratoire soumet les résultats.")
    if v.statut not in ("EN_PREPARATION", "A_CORRIGER"):
        raise _err("Ces résultats sont déjà en cours de validation.")
    if v.suivi.statut != "RECU":
        raise _err("La fiche d'exécution doit être réceptionnée par le service.")
    p = preparation(v)
    if p["demandes_ouvertes"]:
        raise _err("Une demande de complément à la réception n'est pas clôturée.")
    manquants = [x["echantillon"] for x in p["echantillons"] if not x["pret"]]
    if not p["echantillons"] or manquants:
        raise _err("Chaque échantillon doit avoir sa fiche de traitement soumise, sa transcription vérifiée et ses résultats : " + (", ".join(manquants) or "aucun échantillon") + ".")
    _exiger_signature(user)
    from labo_rapports.models import Releve
    from labo_rapports.services import synchroniser_resultats

    releve = Releve.objects.filter(suivi=v.suivi, statut="FINALISE").first()
    if releve:  # les résultats transmis sont exactement ceux de la grille finalisée
        synchroniser_resultats(releve, user)
    v.statut, v.soumis_par, v.soumis_le, v.motif_renvoi = "A_VERIFIER", user, timezone.now(), ""
    v.save()
    _etape(v, "SOUMISSION", user, commentaire)
    notifier_utilisateurs_par_role("GESTIONNAIRE", titre=f"Résultats à vérifier - FET {v.suivi.fiche.numero}", message=f"{v.suivi.laboratoire.nom} : résultats soumis par {_nom(user)}",
                                   type_notification="ESSAI", priorite="HAUTE", lien="/app/circuit#validation")
    return v


@transaction.atomic
def verifier(v, user, commentaire=""):
    _exiger(user, "resultats.verifier", "Seul le chef de service vérifie les résultats.")
    if v.statut != "A_VERIFIER":
        raise _err("Ces résultats ne sont pas en attente de vérification.")
    if v.soumis_par_id == user.pk:
        raise _err("La vérification est faite par le chef de service, pas par le technicien qui a soumis les résultats.")
    _exiger_signature(user)
    v.statut, v.verifie_par, v.verifie_le = "A_VALIDER", user, timezone.now()
    v.save()
    _etape(v, "VERIFICATION", user, commentaire)
    notifier_utilisateurs_par_role("SOUS_DIRECTEUR", titre=f"Résultats à valider - FET {v.suivi.fiche.numero}", message=f"{v.suivi.laboratoire.nom} : vérifiés par {_nom(user)}",
                                   type_notification="ESSAI", priorite="HAUTE", lien="/app/circuit#validation")
    return v


@transaction.atomic
def valider(v, user, destinataire, commentaire=""):
    from qualite import circuit

    _exiger(user, "resultats.valider", "Seul le sous-directeur valide les résultats.")
    if v.statut != "A_VALIDER":
        raise _err("Ces résultats ne sont pas en attente de validation.")
    if user.pk in (v.soumis_par_id, v.verifie_par_id):
        raise _err("La validation est faite par une autre personne que le technicien et le chef de service.")
    if destinataire not in dict(ValidationResultats.DESTINATAIRES):
        raise _err("Choisissez le destinataire de l'édition : réception ou secrétariat.", "destinataire")
    _exiger_signature(user)
    try:
        circuit.transmettre_resultats(v.suivi.fiche, v.suivi.laboratoire_id, user)
    except ValueError as exc:
        raise _err(str(exc))
    v.statut, v.valide_par, v.valide_le, v.destinataire_edition = "VALIDE", user, timezone.now(), destinataire
    v.save()
    _etape(v, "VALIDATION", user, commentaire)
    notifier_utilisateurs_par_role(destinataire, titre=f"Rapport d'essai à éditer - FET {v.suivi.fiche.numero}",
                                   message=f"{v.suivi.laboratoire.nom} : résultats validés par {_nom(user)}. Éditez la page de garde puis envoyez le rapport au client.",
                                   type_notification="ESSAI", priorite="HAUTE", lien="/app/circuit#rapports")
    return v


@transaction.atomic
def renvoyer(v, user, motif):
    """Chef de service : renvoie au technicien. Sous-directeur : renvoie au chef de service."""
    if not (motif or "").strip():
        raise _err("Indiquez ce qui doit être corrigé.", "motif")
    if v.statut == "A_VERIFIER":
        _exiger(user, "resultats.verifier", "Seul le chef de service peut renvoyer les résultats au technicien.")
        v.statut, destinataire = "A_CORRIGER", v.soumis_par
    elif v.statut == "A_VALIDER":
        _exiger(user, "resultats.valider", "Seul le sous-directeur peut renvoyer les résultats au chef de service.")
        v.statut, destinataire = "A_VERIFIER", v.verifie_par
    else:
        raise _err("Aucun renvoi possible à cette étape.")
    v.motif_renvoi = motif.strip()
    v.save()
    _etape(v, "RENVOI", user, motif)
    if destinataire:
        creer_notification(user=destinataire, titre=f"Résultats renvoyés - FET {v.suivi.fiche.numero}", message=motif[:300], type_notification="ALERTE", priorite="HAUTE", lien="/app/circuit#validation")
    return v


def verrou_correction(fiche_saisie):
    """Message d'erreur si les résultats de cette fiche sont en cours de validation (le technicien attend un renvoi pour corriger)."""
    e = fiche_saisie.echantillon
    if e is None or e.fiche_id is None:
        return None
    services = list(e.laboratoires.values_list("pk", flat=True))
    v = ValidationResultats.objects.filter(suivi__fiche_id=e.fiche_id, suivi__laboratoire_id__in=services, statut__in=("A_VERIFIER", "A_VALIDER", "VALIDE")).first()
    if v:
        return f"Les résultats de cet échantillon sont {v.get_statut_display().lower()} : une correction passe par un renvoi du chef de service."
    return None


# ---------------------------------------------------------------- Traçabilité d'un échantillon par son code
def _jour(d):
    """Événement connu à la journée seulement : classé en fin de journée, affiché sans heure."""
    return timezone.make_aware(datetime.combine(d, time(23, 59))) if d else None


def tracabilite(code):
    from qualite.models import Echantillon

    e = Echantillon.objects.filter(code_echantillon__iexact=code.strip()).first()
    if e is None:
        return None
    ev = []

    def add(date, etape, texte, qui=None, date_seule=False):
        if date:
            ev.append({"date": date, "etape": etape, "texte": texte, "par": _nom(qui) if qui else "", "date_seule": date_seule})

    r = getattr(e, "reception", None)
    if r:
        add(r.date_heure_reception, "Réception", f"Échantillon reçu - décision : {r.get_decision_display()}", r.receptionnaire)
    for m in e.mouvements.select_related("agent"):
        lieu = " -> ".join(x for x in (m.de_emplacement, m.vers_emplacement) if x)
        add(m.date_heure, "Stockage", m.get_type_mouvement_display() + (f" : {lieu}" if lieu else ""), m.agent)
    if e.fiche_id:
        f = e.fiche
        add(f.created_at, "Fiche d'exécution", f"FET {f.numero} établie", f.cree_par)
        add(f.date_transmission_laboratoire, "Fiche d'exécution", f"FET {f.numero} transmise au laboratoire")
        for s in f.suivis_labo.select_related("laboratoire"):
            add(s.date_reception, "Laboratoire", f"FET reçue par {s.laboratoire.nom}", s.receptionne_par)
            reg = EntreeRegistre.objects.filter(suivi=s).first()
            if reg:
                add(reg.date_entree, "Registre", f"Inscrit au registre sous le n° {reg.numero}", reg.receptionne_par)
            v = ValidationResultats.objects.filter(suivi=s).first()
            for et in (v.etapes.select_related("auteur") if v else []):
                add(et.date_heure, "Validation", et.get_action_display() + (f" : {et.commentaire}" if et.commentaire else ""), et.auteur)
        for d in f.demandes_complement.all():
            add(d.created_at, "Complément", f"{d.numero} - {d.objet}", d.demandee_par)
            add(d.repondue_le, "Complément", f"{d.numero} - réponse de la réception", d.repondue_par)
        for rap in f.rapports.select_related("laboratoire"):
            add(rap.created_at, "Rapport", f"Rapport d'essai ({rap.laboratoire.nom}) en préparation")
            if rap.date_edition:
                add(_jour(rap.date_edition), "Rapport", f"Rapport {rap.reference} édité (page de garde)", rap.edite_par, True)
            if rap.date_signature:
                add(_jour(rap.date_signature), "Rapport", f"Rapport {rap.reference} signé par le Directeur", None, True)
            for en in rap.envois.select_related("envoye_par"):
                add(en.date_heure, "Envoi", f"Rapport {rap.reference} envoyé ({en.get_canal_display()})", en.envoye_par)
    for a in e.analyses.select_related("technicien", "essai"):
        if a.essai_id:
            add(a.essai.created_at, "Analyse", f"{a.libelle} démarrée (essai {a.essai.numero})", a.technicien)
        else:
            add(_jour(a.date_debut), "Analyse", f"{a.libelle} démarrée", a.technicien, True)
    for t in e.fiches_traitement.all():
        add(t.created_at, "Traitement", f"Fiche de traitement {t.numero} ouverte", t.cree_par)
        add(t.transcription_verifiee_le, "Traitement", "Transcription de la FET vérifiée", t.transcription_verifiee_par)
        for fs in t.fiches.exclude(statut="ANNULEE"):
            add(fs.soumise_le, "Traitement", f"{fs.version.gabarit.titre} soumise", fs.soumise_par)
    ev.sort(key=lambda x: x["date"])
    return {"echantillon": {"id": e.pk, "code": e.code_echantillon, "designation": e.designation, "statut": e.get_statut_display(), "fet": e.fiche.numero if e.fiche_id else None},
            "evenements": ev}
