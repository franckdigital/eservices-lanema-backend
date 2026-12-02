"""DFIR - Lot 12 : portail des entreprises clientes. Toutes les lectures sont limitées à l'entreprise du compte ; les montants internes (coûts, marges) ne sont jamais exposés."""
from django.conf import settings
from django.contrib.auth.models import User
from django.contrib.auth.password_validation import validate_password
from django.contrib.auth.tokens import default_token_generator
from django.core.mail import send_mail
from django.db import transaction
from django.db.models import Q
from django.utils import timezone
from django.utils.encoding import force_bytes
from django.utils.http import urlsafe_base64_decode, urlsafe_base64_encode
from rest_framework.exceptions import ValidationError

from dfir_socle import services as socle
from dfir_socle.models import AffectationFonction
from workflow import engine

from .models import CompteEntreprise, DemandePortail, PartageClient

STATUT_SESSION = {"PLANIFIEE": "Planifiée", "EN_COURS": "En cours", "TERMINEE": "Terminée", "ANNULEE": "Annulée"}
STATUT_MISSION = {"PLANIFIEE": "Planifiée", "EN_COURS": "En cours", "RAPPORT": "Rapport en cours",
                  "RAPPORT_VALIDATION": "Rapport en cours", "TERMINEE": "Terminée", "ANNULEE": "Annulée"}
STATUT_PROJET = {"PROPOSE": "En étude", "EN_VALIDATION": "En étude", "EN_COURS": "En cours", "ACHEVE": "Terminé", "REJETE": "Non retenu", "ABANDONNE": "Abandonné"}
STATUT_DEMANDE = {"BROUILLON": "Reçue", "EN_VALIDATION": "En cours d'étude", "VALIDEE": "Acceptée", "REJETEE": "Non retenue", "PLANIFIEE": "Planifiée", "ANNULEE": "Annulée", "MISSION": "Mission ouverte"}
DEVIS_VISIBLES = ("VALIDE", "ENVOYE", "ACCEPTE", "REFUSE", "FACTURE")


# ---------------------------------------------------------------- Comptes
def peut_gerer(user):
    return socle.peut(user, "FORMATIONS", 2) or socle.peut(user, "ASSISTANCE", 2)


def compte_de(user):
    c = getattr(user, "compte_entreprise_dfir", None)
    return c if c and c.actif and c.entreprise.actif else None


def _lien(user, chemin="mot-de-passe"):
    uid, token = urlsafe_base64_encode(force_bytes(user.pk)), default_token_generator.make_token(user)
    return f"{getattr(settings, 'FRONTEND_BASE_URL', '')}/dfir/entreprise/{chemin}?uid={uid}&token={token}"


def _envoyer(user, sujet, texte):
    send_mail(subject=sujet, message=texte, from_email=getattr(settings, "DEFAULT_FROM_EMAIL", None), recipient_list=[user.email], fail_silently=True)


def _invitation(compte):
    u = compte.user
    _envoyer(u, "Votre accès au portail des entreprises - LANEMA (DFIR)",
             f"Bonjour {u.first_name or ''},\n\nLe LANEMA vous ouvre un accès au portail de la Direction de la Formation, de l'Innovation et de la Recherche pour {compte.entreprise.nom} : "
             f"suivi de vos dossiers, demandes de formation et d'assistance, devis, documents et attestations.\n\nDéfinissez votre mot de passe : {_lien(u)}\n\n"
             "Si vous n'attendiez pas ce message, ignorez-le.")


@transaction.atomic
def inviter(par, entreprise, nom, email, contact=None):
    email = (email or "").strip().lower()
    if not email or "@" not in email:
        raise ValidationError({"email": "Adresse e-mail valide requise."})
    if not (nom or "").strip():
        raise ValidationError({"nom": "Nom du contact requis."})
    if not entreprise.actif:
        raise ValidationError({"entreprise": "Cette entreprise est inactive."})
    if User.objects.filter(Q(username__iexact=email) | Q(email__iexact=email)).exists():
        raise ValidationError({"email": "Cette adresse est déjà utilisée par un autre compte."})
    if contact is not None and contact.entreprise_id != entreprise.pk:
        raise ValidationError({"contact": "Ce contact n'appartient pas à l'entreprise."})
    prenom, _, reste = nom.strip().partition(" ")
    u = User.objects.create(username=email, email=email, first_name=prenom[:150], last_name=reste[:150] or prenom[:150])
    u.set_unusable_password()
    u.save(update_fields=["password"])
    c = CompteEntreprise.objects.create(user=u, entreprise=entreprise, contact=contact, invite_par=par)
    _invitation(c)
    return c


def renvoyer_invitation(compte):
    if compte.user.has_usable_password():
        raise ValidationError({"detail": "Ce compte est déjà activé : utilisez la réinitialisation du mot de passe."})
    _invitation(compte)


def definir_mot_de_passe(uid, token, mot_de_passe):
    try:
        user = User.objects.get(pk=urlsafe_base64_decode(uid).decode(), compte_entreprise_dfir__isnull=False)
    except Exception:
        raise ValidationError({"detail": "Lien invalide."})
    if not default_token_generator.check_token(user, token):
        raise ValidationError({"detail": "Lien invalide ou expiré : demandez-en un nouveau."})
    try:
        validate_password(mot_de_passe, user=user)
    except Exception as exc:
        raise ValidationError({"detail": " ".join(getattr(exc, "messages", [str(exc)]))})
    user.set_password(mot_de_passe)
    user.save(update_fields=["password"])
    return user


def mot_de_passe_oublie(email):
    u = User.objects.filter(email__iexact=(email or "").strip(), is_active=True, compte_entreprise_dfir__actif=True).first()
    if u:
        _envoyer(u, "Réinitialisation de votre mot de passe - portail des entreprises LANEMA", f"Pour choisir un nouveau mot de passe : {_lien(u)}\n\nSi vous n'êtes pas à l'origine de cette demande, ignorez ce message.")


# ---------------------------------------------------------------- Lectures de l'espace entreprise
def _nom(u):
    return (u.get_full_name() or u.username) if u else None


def dossiers(e):
    from dfir_assistance.models import MissionAssistance
    from dfir_formations.models import SessionFormation
    from dfir_recherche.models import ProjetRecherche

    out = []
    sessions = SessionFormation.objects.filter(Q(entreprise=e) | Q(demande__entreprise=e) | Q(inscriptions__participant__entreprise=e)).distinct().select_related("formation")
    for s in sessions.order_by("-date_debut"):
        mes = s.inscriptions.filter(participant__entreprise=e, statut="INSCRIT").count()
        out.append({"type": "formation", "type_libelle": "Formation", "id": s.pk, "libelle": s.formation.titre, "reference": s.code or "", "statut": STATUT_SESSION.get(s.statut, s.statut),
                    "debut": s.date_debut.date(), "fin": s.date_fin_prevue.date() if s.date_fin_prevue else None, "detail": f"{mes} collaborateur(s) inscrit(s)", "lieu": s.lieu or ""})
    for m in MissionAssistance.objects.filter(entreprise=e).exclude(statut__in=("PREPARATION", "OM_VALIDATION")).order_by("-date_demande"):
        out.append({"type": "assistance", "type_libelle": "Assistance technique", "id": m.pk, "libelle": m.objet or m.reference, "reference": m.reference, "statut": STATUT_MISSION.get(m.statut, m.statut),
                    "debut": m.date_debut_prevue, "fin": m.date_fin_prevue, "detail": "Rapport disponible" if m.statut == "TERMINEE" and m.rapport_final else "", "lieu": m.lieu or ""})
    for p in ProjetRecherche.objects.filter(entreprise=e).exclude(statut__in=("PROPOSE", "REJETE")).order_by("-date_debut"):
        out.append({"type": "etude", "type_libelle": "Étude", "id": p.pk, "libelle": p.titre, "reference": p.reference, "statut": STATUT_PROJET.get(p.statut, p.statut),
                    "debut": p.date_debut.date(), "fin": getattr(p, "date_fin_prevue", None), "detail": "", "lieu": ""})
    return out


def demandes(e):
    from dfir_assistance.models import DemandeAssistance
    from dfir_formations.models import DemandeFormation

    out = []
    for d in DemandeFormation.objects.filter(entreprise=e):
        out.append({"type": "formation", "type_libelle": "Formation", "numero": d.numero, "objet": d.intitule, "statut": STATUT_DEMANDE.get(d.statut, d.statut),
                    "motif": d.motif if d.statut == "REJETEE" else "", "date": d.created_at.date(), "portail": hasattr(d, "origine_portail")})
    for d in DemandeAssistance.objects.filter(entreprise=e):
        statut = "MISSION" if d.missions.exists() else d.statut
        out.append({"type": "assistance", "type_libelle": "Assistance technique", "numero": d.numero, "objet": d.objet, "statut": STATUT_DEMANDE.get(statut, statut),
                    "motif": d.motif if d.statut == "REJETEE" else "", "date": d.created_at.date(), "portail": hasattr(d, "origine_portail")})
    return sorted(out, key=lambda x: x["date"], reverse=True)


def catalogue():
    from dfir_formations.models import Formation

    return [{"id": f.pk, "reference": f.reference, "titre": f.titre, "duree_heures": f.duree_heures, "modalite": f.get_modalite_display(), "public_cible": f.public_cible, "objectifs": f.objectifs}
            for f in Formation.objects.filter(actif=True).order_by("titre")]


def _notifier_equipe(titre, message, fonctions):
    vus = set()
    for a in AffectationFonction.objects.filter(fonction__in=fonctions).select_related("user"):
        if a.user_id not in vus and a.user.is_active:
            vus.add(a.user_id)
            engine.notifier(a.user, titre, message, "/dfir/portail")


@transaction.atomic
def demander_formation(compte, d):
    from dfir_formations import services as fs

    if not (d.get("intitule") or "").strip() or not (d.get("besoin") or "").strip():
        raise ValidationError({"detail": "Indiquez l'intitulé de la formation souhaitée et votre besoin."})
    try:
        brut = d.get("nombre_participants")
        n = 1 if brut in (None, "") else int(brut)
    except (TypeError, ValueError):
        raise ValidationError({"nombre_participants": "Nombre invalide."})
    if n < 1:
        raise ValidationError({"nombre_participants": "Au moins un participant."})
    c = compte.contact
    dem = fs.creer_demande({"origine": "ENTREPRISE", "entreprise": compte.entreprise, "contact_nom": c.nom if c else compte.user.get_full_name() or compte.user.username,
                            "contact_email": (c.email if c and c.email else compte.user.email), "contact_telephone": c.telephone if c else "", "formation_id": d.get("formation") or None,
                            "intitule": d["intitule"].strip()[:255], "besoin": d["besoin"].strip(), "nombre_participants": n, "periode_souhaitee": (d.get("periode_souhaitee") or "")[:120],
                            "lieu_souhaite": d.get("lieu_souhaite") if d.get("lieu_souhaite") in ("LANEMA", "SITE_CLIENT", "EN_LIGNE") else "LANEMA"}, compte.user)
    DemandePortail.objects.create(entreprise=compte.entreprise, compte=compte, demande_formation=dem)
    _notifier_equipe("Demande de formation reçue du portail", f"{compte.entreprise.nom} : {dem.intitule} ({dem.numero})", ["DFIR_AGENT_ADMIN", "DFIR_CHEF_FORMATION"])
    return dem


@transaction.atomic
def demander_assistance(compte, d):
    from dfir_assistance import services as asv

    if not (d.get("objet") or "").strip() or not (d.get("besoin") or "").strip():
        raise ValidationError({"detail": "Indiquez l'objet de votre demande et votre besoin."})
    dem = asv.creer_demande({"entreprise": compte.entreprise, "contact": compte.contact, "objet": d["objet"].strip()[:255], "besoin": d["besoin"].strip(),
                             "lieu": (d.get("lieu") or "")[:255], "delai_souhaite": (d.get("delai_souhaite") or "")[:120]}, compte.user)
    DemandePortail.objects.create(entreprise=compte.entreprise, compte=compte, demande_assistance=dem)
    _notifier_equipe("Demande d'assistance reçue du portail", f"{compte.entreprise.nom} : {dem.objet} ({dem.numero})", ["DFIR_AGENT_ADMIN", "DFIR_RESP_ASSISTANCE"])
    return dem


def devis_partages(e):
    from revenue.models import Devis

    ids = PartageClient.objects.filter(entreprise=e, devis__isnull=False).values_list("devis_id", flat=True)
    return Devis.objects.filter(pk__in=ids, statut__in=DEVIS_VISIBLES).order_by("-date_devis")


def devis_json(d):
    return {"id": d.pk, "numero": d.numero, "objet": d.objet, "date": d.date_devis, "validite": d.date_validite, "montant_ht": d.montant_ht, "montant_tva": d.montant_tva,
            "montant_ttc": d.montant_ttc, "statut": d.get_statut_display(), "accepte": d.statut in ("ACCEPTE", "FACTURE")}


def documents_partages(e):
    from core.models import Document

    ids = PartageClient.objects.filter(entreprise=e, document__isnull=False).values_list("document_id", flat=True)
    return Document.objects.filter(pk__in=ids, est_supprime=False).select_related("categorie").order_by("-created_at")


def attestations(e):
    from dfir_elearning.models import CertificatFormation

    return (CertificatFormation.objects.filter(inscription__participant__entreprise=e, annule=False)
            .select_related("inscription__participant", "inscription__session__formation").order_by("-date_delivrance"))


def attestation_json(c):
    from dfir_formations.documents import lien_verification

    i = c.inscription
    return {"id": c.pk, "numero": c.numero, "type": c.get_type_document_display(), "participant": f"{i.participant.prenom} {i.participant.nom}".strip(), "formation": i.session.formation.titre,
            "date": c.date_delivrance.date(), "verification": lien_verification(c)}


def evaluations(e):
    """Enquêtes de satisfaction à remplir (ou déjà remplies) par l'entreprise : missions d'assistance et enquêtes qualité de ses missions."""
    from dfir_assistance.models import EnqueteSatisfaction
    from dfir_qualite.models import ReponseEnquete

    base = getattr(settings, "FRONTEND_BASE_URL", "")
    out = []
    for q in EnqueteSatisfaction.objects.filter(mission__entreprise=e, envoyee_le__isnull=False).select_related("mission"):
        out.append({"libelle": f"Mission {q.mission.reference} : {q.mission.objet or ''}".strip(" :"), "type": "Satisfaction de l'assistance technique", "repondu": q.repondu_le is not None,
                    "date": (q.repondu_le or q.envoyee_le).date(), "note": q.note_globale, "lien": None if q.repondu_le else f"{base}/dfir/assistance/satisfaction/{q.token}",
                    "chemin": None if q.repondu_le else f"/dfir/assistance/satisfaction/{q.token}"})
    for r in ReponseEnquete.objects.filter(enquete__mission__entreprise=e, envoyee_le__isnull=False).select_related("enquete"):
        out.append({"libelle": r.enquete.titre, "type": "Enquête de satisfaction", "repondu": r.repondu_le is not None, "date": (r.repondu_le or r.envoyee_le).date(), "note": None,
                    "lien": None if r.repondu_le else f"{base}/dfir/qualite/enquete/{r.token}", "chemin": None if r.repondu_le else f"/dfir/qualite/enquete/{r.token}"})
    return sorted(out, key=lambda x: (x["repondu"], x["date"]), reverse=False)


def partager(par, entreprise, devis=None, document=None, message=""):
    if (devis is None) == (document is None):
        raise ValidationError({"detail": "Indiquez un devis ou un document."})
    if devis is not None:
        if devis.direction_id != getattr(socle.direction_dfir(), "pk", None):
            raise ValidationError({"devis": "Seuls les devis de la DFIR peuvent être partagés."})
        if not entreprise.tiers_id or devis.tiers_id != entreprise.tiers_id:
            raise ValidationError({"devis": "Ce devis n'est pas établi au nom de cette entreprise."})
        if devis.statut not in DEVIS_VISIBLES:
            raise ValidationError({"devis": "Le devis doit d'abord être validé par la DAAF."})
    else:
        if document.confidentialite == "confidentiel":
            raise ValidationError({"document": "Un document confidentiel ne peut pas être partagé avec une entreprise."})
        if document.est_supprime:
            raise ValidationError({"document": "Document supprimé."})
    if PartageClient.objects.filter(entreprise=entreprise, devis=devis, document=document).exists():
        raise ValidationError({"detail": "Déjà partagé avec cette entreprise."})
    p = PartageClient.objects.create(entreprise=entreprise, devis=devis, document=document, message=(message or "")[:255], partage_par=par)
    for c in entreprise.comptes_portail.filter(actif=True).select_related("user"):
        engine.notifier(c.user, "Nouveau document disponible", f"{entreprise.nom} : {(devis and 'devis ' + (devis.numero or '')) or document.titre}", "/dfir/entreprise")
    return p

