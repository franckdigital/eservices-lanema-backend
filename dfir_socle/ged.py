"""DFIR - Lot 11 : espace documentaire de la DFIR dans la GED du LANEMA (aucune seconde GED).

Un document de la DFIR est un document ordinaire de la GED (core.Document : versions, accès, journal, archivage, partage) qui est
  - classé dans l'arbre de catégories « DFIR » (classement par type), et/ou
  - rattaché à un dossier de la DFIR (session, mission, projet, convention...) par le rattachement générique de la GED.
Ce module ne porte que les règles propres à la DFIR : arbre de classement, visibilité et droits selon la matrice DFIR (module GED),
liste des dossiers, et dépôt automatique des livrables produits par les modules de la DFIR.
"""
import os

from django.contrib.contenttypes.models import ContentType
from django.core.files.base import ContentFile
from django.db.models import Q
from rest_framework.exceptions import PermissionDenied, ValidationError

from . import services as socle

RACINE = "DFIR"
MODULE = "GED"
# Arbre de classement : domaine -> types de documents. Les durées de conservation ne sont pas fixées ici (à arrêter par le LANEMA).
ARBRE = [
    ("Formation", ["Programmes de formation", "Supports pédagogiques", "Convocations et émargements", "Attestations et certificats", "Plan de formation"]),
    ("Formateurs et experts", ["Dossiers des intervenants", "Vacations"]),
    ("Assistance technique", ["Ordres de mission", "Comptes rendus de mission", "Rapports de mission"]),
    ("Recherche et études", ["Rapports d'étude", "Rapports de recherche", "Publications"]),
    ("Innovation", ["Prototypes", "Méthodes et procédés"]),
    ("Partenariats", ["Conventions", "Comptes rendus de réunion"]),
    ("Ressources pédagogiques", ["Bibliothèque de ressources"]),
    ("Qualité", ["Procédures", "Rapports d'audit", "Non-conformités et actions"]),
    ("Finances", ["Devis", "Études de coûts"]),
    ("Pilotage", ["Rapports d'activité", "Notes et décisions"]),
]

# Dossiers auxquels un document peut être rattaché : code -> (application, modèle, libellé)
DOSSIERS = {
    "formation": ("dfir_formations", "formation", "Formation"), "session": ("dfir_formations", "sessionformation", "Session de formation"),
    "demande_formation": ("dfir_formations", "demandeformation", "Demande de formation"), "mission": ("dfir_assistance", "missionassistance", "Mission d'assistance"),
    "demande_assistance": ("dfir_assistance", "demandeassistance", "Demande d'assistance"), "projet_recherche": ("dfir_recherche", "projetrecherche", "Projet de recherche ou étude"),
    "projet_innovation": ("dfir_innovation", "projetinnovation", "Projet d'innovation"), "convention": ("dfir_partenariats", "conventionpartenariat", "Convention de partenariat"),
    "partenaire": ("dfir_partenariats", "partenaire", "Partenaire"), "intervenant": ("dfir_formateurs", "formateurdfir", "Formateur ou expert"),
    "entreprise": ("dfir_participants", "entreprisedfir", "Entreprise cliente"),
}
INTERVENANTS = {"DFIR_FORMATEUR", "DFIR_EXPERT"}


def _categorie():
    from core.models import CategorieDocument

    return CategorieDocument


def racine():
    return _categorie().objects.filter(nom=RACINE, parent__isnull=True).first()


def mettre_en_place_categories():
    """Crée l'arbre de classement de la DFIR dans la GED (relançable, ne modifie pas ce qui existe)."""
    C = _categorie()
    r, cree_racine = C.objects.get_or_create(nom=RACINE, parent=None, defaults={"description": "Documents de la Direction de la Formation, de l'Innovation et de la Recherche", "icone": "🎓"})
    n = int(cree_racine)
    for domaine, types in ARBRE:
        d, c = C.objects.get_or_create(nom=domaine, parent=r)
        n += int(c)
        for t in types:
            n += int(C.objects.get_or_create(nom=t, parent=d)[1])
    return n


def ids_categories():
    r = racine()
    if r is None:
        return []
    C, ids, front = _categorie(), [r.pk], [r.pk]
    while front:
        front = list(C.objects.filter(parent_id__in=front).values_list("pk", flat=True))
        ids += front
    return ids


def categories():
    """Catégories de la DFIR à plat, avec leur chemin (« Formation › Attestations et certificats »)."""
    C, r = _categorie(), racine()
    if r is None:
        return []
    par_parent = {}
    for c in C.objects.filter(pk__in=ids_categories()).exclude(pk=r.pk).order_by("nom"):
        par_parent.setdefault(c.parent_id, []).append(c)
    out = []

    def descendre(parent_id, chemin):
        for c in par_parent.get(parent_id, []):
            ch = f"{chemin} › {c.nom}" if chemin else c.nom
            enfants = par_parent.get(c.pk, [])
            out.append({"id": c.pk, "nom": c.nom, "chemin": ch, "feuille": not enfants, "duree_conservation_ans": c.duree_conservation_ans})
            descendre(c.pk, ch)

    descendre(r.pk, "")
    return out


def q_dfir():
    """Documents de la DFIR : classés dans l'arbre DFIR ou rattachés à un dossier de la DFIR."""
    return Q(categorie_id__in=ids_categories()) | Q(content_type__app_label__startswith="dfir_")


def est_dfir(doc):
    if doc.categorie_id and doc.categorie_id in set(ids_categories()):
        return True
    return bool(doc.content_type_id and doc.content_type.app_label.startswith("dfir_"))


# ---------------------------------------------------------------- Droits (matrice DFIR, module GED : 1 consultation, 2 dépôt, 3 validation)
def niveau(user):
    return socle.niveau(user, MODULE) if socle.membre_dfir(user) else 0


def intervenant_seul(user):
    """Formateur ou expert sans autre fonction : ne voit que les documents publics, les siens et ceux qui lui sont ouverts."""
    f = socle.fonctions_de(user)
    return bool(f) and f <= INTERVENANTS


def visibilite(user):
    """Condition Q des documents DFIR visibles par l'utilisateur (hors administrateurs de l'archive)."""
    from core.models import DocumentAccess

    ouvert = Q(auteur=user) | Q(confidentialite="public") | Q(pk__in=DocumentAccess.objects.filter(user=user).values("document_id"))
    n = niveau(user)
    if n >= 1 and not intervenant_seul(user):
        ouvert |= Q(confidentialite="interne")
        if n >= 3:
            ouvert |= Q(confidentialite="confidentiel")
    return ouvert


def peut_voir(user, doc):
    if doc.auteur_id == user.pk or doc.confidentialite == "public":
        return True
    from core.models import DocumentAccess

    if DocumentAccess.objects.filter(document=doc, user=user).exists():
        return True
    n = niveau(user)
    if n < 1 or intervenant_seul(user):
        return False
    return doc.confidentialite == "interne" or (doc.confidentialite == "confidentiel" and n >= 3)


def exiger(user, minimum, doc=None, auteur_ok=False):
    if auteur_ok and doc is not None and doc.auteur_id == user.pk:
        return
    if niveau(user) < minimum:
        raise PermissionDenied("Droits insuffisants sur les documents de la DFIR.")


def dossier_ct(code):
    if code not in DOSSIERS:
        raise ValidationError({"dossier_type": "Type de dossier inconnu."})
    app, modele, _ = DOSSIERS[code]
    return ContentType.objects.get(app_label=app, model=modele)


def preparer_creation(user, donnees, espace, dossier_type, dossier_id, controle_droits=True):
    """Contrôle et complète un nouveau document de la DFIR (appelé par la création de la GED) ; retourne les champs à ajouter."""
    extra = {}
    if dossier_type or dossier_id:
        ct = dossier_ct(dossier_type)
        if not ct.model_class().objects.filter(pk=dossier_id or 0).exists():
            raise ValidationError({"dossier_id": "Dossier introuvable."})
        extra.update(content_type=ct, object_id=dossier_id)
    cat = donnees.get("categorie")
    if cat is not None and cat.pk not in set(ids_categories()) and espace == "dfir":
        raise ValidationError({"categorie": "Choisissez une catégorie de l'espace documentaire de la DFIR."})
    if cat is None and espace == "dfir":
        extra["categorie"] = racine()
    if controle_droits:
        exiger(user, 2)
    return extra


# ---------------------------------------------------------------- Dossiers
def libelle_dossier(code, o):
    if code in ("session", "demande_formation", "mission", "demande_assistance", "projet_recherche", "projet_innovation"):
        from dfir_finance import services as fin

        return fin.libelle_activite(code, o)
    if code == "formation":
        return f"{o.reference} · {o.titre}"
    if code == "convention":
        return f"{o.numero or 'Convention'} · {o.objet}"
    if code == "partenaire":
        return o.nom
    if code == "intervenant":
        return o.nom_complet
    return o.nom


def dossiers(code, q=""):
    ct = dossier_ct(code)
    qs = ct.model_class().objects.all().order_by("-pk")[:300]
    out = [{"id": o.pk, "libelle": libelle_dossier(code, o)} for o in qs]
    q = (q or "").lower()
    return [d for d in out if q in d["libelle"].lower()] if q else out


def dossier_de(doc):
    if not (doc.content_type_id and doc.content_type.app_label.startswith("dfir_")):
        return None
    for code, (app, modele, lib) in DOSSIERS.items():
        if doc.content_type.app_label == app and doc.content_type.model == modele:
            o = doc.content_object
            return {"type": code, "type_libelle": lib, "id": doc.object_id, "libelle": libelle_dossier(code, o) if o else None}
    return None


# ---------------------------------------------------------------- Dépôt automatique des livrables de la DFIR
def _type_fichier(nom):
    ext = os.path.splitext(nom)[1].lower()
    return {".pdf": "pdf", ".doc": "word", ".docx": "word", ".odt": "word", ".xls": "excel", ".xlsx": "excel", ".ods": "excel", ".csv": "excel",
            ".png": "image", ".jpg": "image", ".jpeg": "image", ".gif": "image"}.get(ext, "autre")


def deposer(fichier, *, titre, chemin_categorie, code_dossier, dossier, auteur, confidentialite="interne", commentaire=""):
    """Dépose dans la GED un fichier produit par un module de la DFIR (rapport de mission, convention signée, rapport de recherche...).
    Idempotent : un fichier déjà déposé (même nom et même contenu) est ignoré ; un fichier différent pour le même dossier et le même titre devient une nouvelle version."""
    import hashlib

    from core.models import CategorieDocument, Document, DocumentLog, DocumentVersion

    if not fichier:
        return None
    ct = dossier_ct(code_dossier) if code_dossier else None
    cat = None
    for nom in chemin_categorie:
        cat = CategorieDocument.objects.filter(nom=nom, parent=cat if cat else racine()).first() or cat
    contenu = fichier.read() if hasattr(fichier, "read") else fichier
    if hasattr(fichier, "seek"):
        fichier.seek(0)
    nom = os.path.basename(getattr(fichier, "name", "") or "document")
    empreinte = hashlib.sha256(contenu).hexdigest()
    existant = Document.objects.filter(content_type=ct, object_id=dossier.pk if dossier else None, titre=titre, est_supprime=False).first()
    if existant and existant.hash_sha256 == empreinte:
        return existant
    if existant:
        DocumentVersion.objects.get_or_create(document=existant, numero_version=existant.version,
                                              defaults={"fichier": existant.fichier, "nom_fichier_original": existant.nom_fichier_original, "hash_sha256": existant.hash_sha256,
                                                        "taille_fichier": existant.taille_fichier, "auteur": existant.auteur, "commentaire": "Version précédente archivée automatiquement"})
        existant.fichier = ContentFile(contenu, name=nom)
        existant.hash_sha256 = ""
        existant.version += 1
        existant.save()
        DocumentVersion.objects.create(document=existant, numero_version=existant.version, fichier=existant.fichier, auteur=auteur, commentaire=commentaire or "Nouvelle version déposée par le module d'origine")
        DocumentLog.objects.create(document=existant, utilisateur=auteur, action="nouvelle_version", details=f"v{existant.version} (dépôt automatique)")
        return existant
    doc = Document.objects.create(titre=titre, categorie=cat or racine(), fichier=ContentFile(contenu, name=nom), type_fichier=_type_fichier(nom),
                                  confidentialite=confidentialite, auteur=auteur, content_type=ct, object_id=dossier.pk if dossier else None, description=commentaire,
                                  service=getattr(getattr(auteur, "profile", None), "service", None) if auteur else None)
    DocumentLog.objects.create(document=doc, utilisateur=auteur, action="creation", details="Dépôt automatique depuis la DFIR")
    return doc
