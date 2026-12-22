"""Règles métier du lot A1 : cycle de vie des méthodes et des limites, modèles de fiches, import des anciens fichiers."""
import hashlib
from datetime import timedelta

from django.core.files.base import ContentFile
from django.db import transaction
from django.db.models import Q
from django.utils import timezone
from rest_framework.exceptions import ValidationError

from . import analyse_fichiers
from .models import ImportFichier, LimiteApplicable, ModeleFiche, VersionMethode, VersionModeleFiche


# ---------------------------------------------------------------- Méthodes versionnées
@transaction.atomic

def _notifier_valideurs(titre, message, lien, auteur):
    from notifications.models import notifier_permission

    notifier_permission("referentiels.valider", titre, message, type_notification="QUALITE", priorite="HAUTE", lien=lien, exclure=auteur)


def _notifier_auteur(auteur, titre, message, lien, alerte=False):
    if auteur is None:
        return
    from notifications.models import creer_notification

    creer_notification(auteur, titre, message, type_notification="ALERTE" if alerte else "QUALITE", priorite="HAUTE" if alerte else "NORMALE", lien=lien)

def creer_methode(user, methode_data, version_data=None):
    from .models import MethodeAnalyse

    familles, labos = methode_data.pop("familles", []), methode_data.pop("laboratoires", [])
    m = MethodeAnalyse.objects.create(cree_par=user, **methode_data)
    m.familles.set(familles)
    m.laboratoires.set(labos)
    v = VersionMethode.objects.create(methode=m, numero=1, redigee_par=user, motif="Première version", **(version_data or {}))
    return m, v


@transaction.atomic
def nouvelle_version(methode, user, motif=""):
    """Copie la dernière version (étapes, paramètres, normes) en brouillon : une version validée n'est jamais modifiée."""
    if methode.versions.filter(statut__in=("BROUILLON", "EN_VALIDATION")).exists():
        raise ValidationError({"detail": "Une version est déjà en cours de rédaction ou de validation pour cette méthode."})
    base = methode.versions.order_by("-numero").first()
    v = VersionMethode.objects.create(methode=methode, numero=(base.numero + 1) if base else 1, redigee_par=user, motif=(motif or "")[:255],
                                      principe=base.principe if base else "", domaine_application=base.domaine_application if base else "", precautions=base.precautions if base else "")
    if base:
        v.normes.set(base.normes.all())
        for e in base.etapes.all():
            e.pk, e.version = None, v
            e.save()
        for p in base.parametres.all():
            p.pk, p.version = None, v
            p.save()
    return v


def _brouillon(v):
    if v.statut != "BROUILLON":
        raise ValidationError({"detail": "Seule une version en brouillon peut être modifiée : créez une nouvelle version."})


def soumettre_version(v, user):
    _brouillon(v)
    if not v.parametres.exists():
        raise ValidationError({"detail": "Indiquez au moins un paramètre couvert par la méthode."})
    if not v.etapes.exists():
        raise ValidationError({"detail": "Décrivez au moins une étape du protocole opératoire."})
    v.statut, v.motif_rejet = "EN_VALIDATION", ""
    v.save(update_fields=["statut", "motif_rejet"])
    _notifier_valideurs(f"Méthode à valider : {v.methode.code} v{v.numero}", f"{v.methode.intitule} - soumise par {_qui(user)}", "/app/referentiels#methodes", user)
    return v


@transaction.atomic
def valider_version(v, user, date_effet=None):
    if v.statut != "EN_VALIDATION":
        raise ValidationError({"detail": "Seule une version soumise à validation peut être validée."})
    if v.redigee_par_id == user.pk:
        raise ValidationError({"detail": "La validation est faite par une autre personne que le rédacteur de la méthode."})
    effet = date_effet or v.date_effet or timezone.localdate()
    for ancienne in v.methode.versions.filter(statut="VALIDEE").exclude(pk=v.pk):
        ancienne.statut, ancienne.date_fin = "OBSOLETE", min(ancienne.date_fin or effet - timedelta(days=1), effet - timedelta(days=1))
        ancienne.save(update_fields=["statut", "date_fin"])
    v.statut, v.date_effet, v.date_fin, v.validee_par, v.validee_le = "VALIDEE", effet, None, user, timezone.now()
    v.save()
    _notifier_auteur(v.redigee_par, f"Méthode validée : {v.methode.code} v{v.numero}", f"{v.methode.intitule} - en vigueur le {effet:%d/%m/%Y}, validée par {_qui(user)}", "/app/referentiels#methodes")
    return v


def rejeter_version(v, user, motif):
    if v.statut != "EN_VALIDATION":
        raise ValidationError({"detail": "Seule une version soumise à validation peut être renvoyée."})
    if not (motif or "").strip():
        raise ValidationError({"motif": "Indiquez ce qui doit être corrigé."})
    v.statut, v.motif_rejet = "BROUILLON", motif.strip()
    v.save(update_fields=["statut", "motif_rejet"])
    if v.redigee_par_id != user.pk:
        _notifier_auteur(v.redigee_par, f"Méthode à corriger : {v.methode.code} v{v.numero}", v.motif_rejet[:300], "/app/referentiels#methodes", alerte=True)
    return v


def version_en_vigueur(methode, jour=None):
    jour = jour or timezone.localdate()
    return methode.versions.filter(statut__in=("VALIDEE", "OBSOLETE"), date_effet__lte=jour).filter(Q(date_fin__isnull=True) | Q(date_fin__gte=jour)).order_by("-numero").first()


# ---------------------------------------------------------------- Limites applicables
def limites_applicables(parametre, matrice=None, jour=None):
    """Limites validées en vigueur à `jour` pour le paramètre ; les limites propres à la matrice passent avant celles valables pour toutes les matrices."""
    jour = jour or timezone.localdate()
    # une limite abrogée reste applicable jusqu'à sa date de fin (relecture d'analyses anciennes)
    qs = LimiteApplicable.objects.filter(parametre=parametre, statut__in=("VALIDEE", "ABROGEE"), date_effet__lte=jour).filter(Q(date_fin__isnull=True) | Q(date_fin__gte=jour))
    qs = qs.filter(Q(matrice=matrice) | Q(matrice__isnull=True)) if matrice is not None else qs.filter(matrice__isnull=True)
    return sorted(qs.select_related("matrice", "norme", "unite"), key=lambda l: (l.matrice_id is None, -l.date_effet.toordinal()))


def controler_limite(l):
    if l.type_limite in ("MAX", "PLAGE") and l.valeur_max is None:
        raise ValidationError({"valeur_max": "Valeur maximale requise pour ce type de limite."})
    if l.type_limite in ("MIN", "PLAGE") and l.valeur_min is None:
        raise ValidationError({"valeur_min": "Valeur minimale requise pour ce type de limite."})
    if l.type_limite == "PLAGE" and l.valeur_min is not None and l.valeur_max is not None and l.valeur_min > l.valeur_max:
        raise ValidationError({"valeur_min": "Le minimum dépasse le maximum."})
    if l.type_limite == "ABSENCE" and not (l.mention or "").strip():
        raise ValidationError({"mention": "Précisez l'exigence (ex. absence dans 25 g)."})
    if l.date_fin and l.date_fin < l.date_effet:
        raise ValidationError({"date_fin": "La fin de validité précède la date d'effet."})
    if not (l.norme_id or (l.reference_texte or "").strip()):
        raise ValidationError({"norme": "Indiquez la norme ou le texte de référence de cette limite."})


def valider_limite(l, user):
    if l.statut != "BROUILLON":
        raise ValidationError({"detail": "Seule une limite en brouillon peut être validée."})
    if l.saisi_par_id == user.pk:
        raise ValidationError({"detail": "La validation est faite par une autre personne que celle qui a saisi la limite."})
    controler_limite(l)
    voisines = LimiteApplicable.objects.filter(parametre=l.parametre, matrice=l.matrice, norme=l.norme, statut__in=("VALIDEE", "ABROGEE")).exclude(pk=l.pk)
    for v in voisines:
        if (v.date_fin is None or v.date_fin >= l.date_effet) and (l.date_fin is None or l.date_fin >= v.date_effet):
            raise ValidationError({"detail": f"Cette limite chevauche une limite validée ({v.date_effet:%d/%m/%Y}" + (f" au {v.date_fin:%d/%m/%Y}" if v.date_fin else " sans fin") + ") : abrogez-la ou fixez sa date de fin."})
    l.statut, l.validee_par, l.validee_le = "VALIDEE", user, timezone.now()
    l.save(update_fields=["statut", "validee_par", "validee_le"])
    _notifier_auteur(l.saisi_par, f"Limite validée : {l.parametre.libelle}", f"{_limite(l)} - validée par {_qui(user)}", "/app/referentiels#limites")
    return l


def limite_saisie(l, user):
    _notifier_valideurs(f"Limite à valider : {l.parametre.libelle}", f"{_limite(l)} - saisie par {_qui(user)}", "/app/referentiels#limites", user)


def _limite(l):
    return f"{l.matrice.libelle if l.matrice_id else 'toutes matrices'} · {l.norme.reference if l.norme_id else l.reference_texte}"


def abroger_limite(l, user, date_fin=None):
    if l.statut != "VALIDEE":
        raise ValidationError({"detail": "Seule une limite validée peut être abrogée."})
    l.statut, l.date_fin = "ABROGEE", date_fin or timezone.localdate()
    l.save(update_fields=["statut", "date_fin"])
    return l


# ---------------------------------------------------------------- Modèles de fiches et import
def _lire(fichier):
    contenu = fichier.read()
    return contenu, hashlib.sha256(contenu).hexdigest()


@transaction.atomic
def deposer_version_modele(modele, fichier, user, commentaire=""):
    contenu, empreinte = _lire(fichier)
    type_doc, analyse = analyse_fichiers.analyser(fichier.name, contenu)
    if type_doc != modele.type_document:
        raise ValidationError({"fichier": f"Ce modèle est un document {modele.get_type_document_display()} : déposez un fichier du même type."})
    dernier = modele.versions.order_by("-numero").first()
    if dernier and dernier.hash_sha256 == empreinte:
        raise ValidationError({"fichier": "Ce fichier est identique à la dernière version déposée."})
    if modele.versions.filter(statut="BROUILLON").exists():
        raise ValidationError({"detail": "Une version est déjà en brouillon : validez-la ou supprimez-la avant d'en déposer une autre."})
    v = VersionModeleFiche.objects.create(modele=modele, numero=(dernier.numero + 1) if dernier else 1, fichier=ContentFile(contenu, name=fichier.name), nom_original=fichier.name[:255],
                                             hash_sha256=empreinte, taille=len(contenu), commentaire=(commentaire or "")[:255], analyse=analyse, depose_par=user)
    _notifier_valideurs(f"Modèle de fiche à valider : {modele.code} v{v.numero}", f"{modele.titre} - déposé par {_qui(user)}", "/app/referentiels#modeles", user)
    return v


@transaction.atomic
def valider_version_modele(v, user):
    if v.statut != "BROUILLON":
        raise ValidationError({"detail": "Seule une version en brouillon peut être validée."})
    if v.depose_par_id == user.pk:
        raise ValidationError({"detail": "La validation est faite par une autre personne que celle qui a déposé le modèle."})
    v.modele.versions.filter(statut="VALIDE").update(statut="OBSOLETE")
    v.statut, v.validee_par, v.validee_le = "VALIDE", user, timezone.now()
    v.save(update_fields=["statut", "validee_par", "validee_le"])
    _notifier_auteur(v.depose_par, f"Modèle de fiche validé : {v.modele.code} v{v.numero}", f"{v.modele.titre} - validé par {_qui(user)}", "/app/referentiels#modeles")
    return v


def importer(fichier, user, note=""):
    contenu, empreinte = _lire(fichier)
    type_doc, analyse = analyse_fichiers.analyser(fichier.name, contenu)
    if ImportFichier.objects.filter(hash_sha256=empreinte).exclude(statut="REJETE").exists():
        raise ValidationError({"fichier": "Ce fichier a déjà été importé."})
    return ImportFichier.objects.create(fichier=ContentFile(contenu, name=fichier.name), nom_original=fichier.name[:255], type_document=type_doc, hash_sha256=empreinte, taille=len(contenu),
                                        analyse=analyse, note=(note or "")[:255], cree_par=user)


@transaction.atomic
def rattacher_import(imp, user, modele=None, nouveau=None):
    """Rattache l'import à un modèle existant (nouvelle version) ou crée un modèle : le fichier devient la première version, en brouillon."""
    if imp.statut != "ANALYSE":
        raise ValidationError({"detail": "Cet import a déjà été traité."})
    if modele is None:
        if not nouveau or not nouveau.get("code") or not nouveau.get("titre"):
            raise ValidationError({"detail": "Choisissez un modèle existant ou renseignez le code et le titre du nouveau modèle."})
        if ModeleFiche.objects.filter(code=nouveau["code"]).exists():
            raise ValidationError({"code": "Ce code de modèle existe déjà."})
        modele = ModeleFiche.objects.create(type_document=imp.type_document, cree_par=user, **nouveau)
    if modele.type_document != imp.type_document:
        raise ValidationError({"detail": "Le type du modèle ne correspond pas à celui du fichier importé."})
    dernier = modele.versions.order_by("-numero").first()
    if modele.versions.filter(statut="BROUILLON").exists():
        raise ValidationError({"detail": "Ce modèle a déjà une version en brouillon."})
    imp.fichier.open("rb")
    v = VersionModeleFiche.objects.create(modele=modele, numero=(dernier.numero + 1) if dernier else 1, fichier=ContentFile(imp.fichier.read(), name=imp.nom_original), nom_original=imp.nom_original,
                                          hash_sha256=imp.hash_sha256, taille=imp.taille, commentaire=f"Importé depuis l'ancien fichier {imp.nom_original}", analyse=imp.analyse, depose_par=user)
    imp.statut, imp.modele_version = "RATTACHE", v
    imp.save(update_fields=["statut", "modele_version"])
    return v


def _qui(user):
    return (user.get_full_name() or user.username) if user else "—"
