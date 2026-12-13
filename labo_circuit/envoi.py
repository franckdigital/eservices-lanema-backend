"""Envoi du rapport d'essai (page de garde comprise) au client : espace client, e-mail (compte d'envoi de l'agent), WhatsApp."""
from urllib.parse import quote

from django.db import transaction
from rest_framework.exceptions import PermissionDenied, ValidationError

from clients.permissions_catalog import user_has_permission
from facturation import email_service
from facturation.models import CompteEmailLabo

from .models import EnvoiRapport


def _err(message, champ="detail"):
    return ValidationError({champ: message})


def exiger_edition(user):
    if not (user_has_permission(user, "rapports.editer") or user_has_permission(user, "echantillons.manage")):
        raise PermissionDenied("Seuls la réception et le secrétariat envoient les rapports d'essai.")


def _client(rapport):
    c = rapport.fiche.demande.client
    profil = getattr(c, "client_profile", None)
    return c, (getattr(profil, "raison_sociale", "") or c.get_full_name() or c.username), (getattr(profil, "telephone", "") or "")


def _pret(rapport):
    if rapport.statut not in ("SIGNE", "REMIS"):
        raise _err("Le rapport doit être édité (page de garde) et signé avant l'envoi au client.")


def _mettre_dans_espace(rapport):
    from qualite import circuit

    if rapport.statut == "SIGNE":
        circuit.remettre_rapport(rapport)
        rapport.refresh_from_db()


def message_par_defaut(rapport):
    _, nom, _ = _client(rapport)
    sujet = f"Votre rapport d'essai {rapport.reference} - LANEMA"
    corps = (f"Bonjour {nom},\n\nVeuillez trouver ci-joint le rapport d'essai {rapport.reference} ({rapport.laboratoire.nom}), "
             f"relatif à la demande {rapport.fiche.demande.numero}.\n\nIl est également disponible dans votre espace client, rubrique « Résultats ».\n\nLe service réception du LANEMA")
    return sujet, corps


@transaction.atomic
def remettre_espace(rapport, user):
    exiger_edition(user)
    _pret(rapport)
    _mettre_dans_espace(rapport)
    c, _, _ = _client(rapport)
    return EnvoiRapport.objects.create(rapport=rapport, canal="ESPACE", destinataires=[c.email] if c.email else [], envoye_par=user)


def envoyer_email(rapport, user, data):
    from qualite.pdf_circuit import rapport_pdf

    exiger_edition(user)
    _pret(rapport)
    c, _, _ = _client(rapport)
    destinataires = email_service.parse_adresses(data.get("destinataires")) or ([c.email] if c.email else [])
    cc = email_service.parse_adresses(data.get("cc"))
    if not destinataires:
        raise _err("Indiquez au moins un destinataire.")
    invalides = email_service.adresses_invalides(destinataires + cc)
    if invalides:
        raise _err(f"Adresse(s) invalide(s) : {', '.join(invalides)}")
    sujet_def, corps_def = message_par_defaut(rapport)
    sujet, corps = (data.get("sujet") or sujet_def).strip(), (data.get("corps") or corps_def).strip()
    comptes = CompteEmailLabo.objects.filter(utilisateur=user, actif=True)
    compte = (comptes.filter(pk=data.get("compte")).first() if data.get("compte") else None) or comptes.first()
    if compte is None:
        raise _err("Aucun compte d'envoi configuré : renseignez-le dans Service Réception > Paramètres > Messagerie.")
    pdf = rapport_pdf(rapport)
    res = email_service.envoyer(compte, destinataires, cc, sujet, corps, [(f"Rapport_essai_{(rapport.reference or rapport.pk)}.pdf".replace("/", "-"), pdf, "application/pdf")])
    envoi = EnvoiRapport.objects.create(rapport=rapport, canal="EMAIL", destinataires=destinataires + cc, sujet=sujet[:255], succes=res["success"],
                                        erreur="" if res["success"] else res["message"], envoye_par=user)
    if not res["success"]:
        raise _err(res["message"])
    _mettre_dans_espace(rapport)
    return envoi


def lien_whatsapp(rapport, user, telephone=None):
    """Prépare le message WhatsApp (lien wa.me) : le PDF est téléchargé puis joint par l'agent, le client le retrouve aussi dans son espace."""
    from django.conf import settings

    exiger_edition(user)
    _pret(rapport)
    c, nom, tel = _client(rapport)
    numero = email_service.normaliser_telephone_whatsapp(telephone or tel)
    if not numero:
        raise _err("Numéro WhatsApp du client manquant.", "telephone")
    espace = f"{getattr(settings, 'FRONTEND_BASE_URL', '').rstrip('/')}/client-labo/client/resultats"
    texte = (f"Bonjour {nom}, votre rapport d'essai {rapport.reference} ({rapport.laboratoire.nom}) est disponible. "
             f"Vous pouvez le télécharger dans votre espace client : {espace}. Le service réception du LANEMA")
    _mettre_dans_espace(rapport)
    envoi = EnvoiRapport.objects.create(rapport=rapport, canal="WHATSAPP", destinataires=[numero], sujet=texte[:255], envoye_par=user)
    return envoi, f"https://wa.me/{numero}?text={quote(texte)}"
