"""Fiche de traitement des calculs d'un échantillon : un bloc de calcul par paramètre, fiche de paillasse scannée, statut global."""
import os

from django.db import transaction
from django.utils import timezone
from rest_framework.exceptions import ValidationError

from qualite.models import CompteurSequence

from .models import FicheSaisie, FicheTraitement, GabaritFiche, PieceTraitement

EXTENSIONS = {".jpg", ".jpeg", ".png", ".webp", ".pdf"}
TAILLE_MAX = 15 * 1024 * 1024


def _err(message, champ="detail"):
    return ValidationError({champ: message})


def traitement_pour(echantillon, user, service=None):
    """Fiche de traitement ouverte de l'échantillon (créée au besoin)."""
    # la FET de l'échantillon est relue en base : l'objet reçu peut être antérieur à son rattachement à la fiche d'exécution
    fet_id = type(echantillon).objects.filter(pk=echantillon.pk).values_list("fiche_id", flat=True).first()
    t = echantillon.fiches_traitement.filter(statut="EN_COURS").order_by("-id").first() or echantillon.fiches_traitement.order_by("-id").first()
    if t:
        champs = []
        if t.statut != "EN_COURS":
            t.statut = "EN_COURS"
            champs.append("statut")
        if fet_id and t.fiche_travaux_id != fet_id:
            t.fiche_travaux_id = fet_id
            champs.append("fiche_travaux")
        if service is not None and t.service_id is None:
            t.service = service
            champs.append("service")
        if champs:
            t.save(update_fields=champs + ["updated_at"])
        return t
    annee = timezone.localdate().year
    return FicheTraitement.objects.create(numero=f"TRT-{annee}-{CompteurSequence.suivant(f'TRT-{annee}'):04d}", echantillon=echantillon, fiche_travaux_id=fet_id,
                                          service=service, technicien=user, cree_par=user)


@transaction.atomic
def creer(echantillon, user, service=None):
    if echantillon.statut in ("REJETE", "ARCHIVE"):
        raise _err("Échantillon refusé ou archivé.")
    return traitement_pour(echantillon, user, service)


def parametres_du_gabarit(version):
    from .services import champs

    return [c["parametre"] for c in champs(version.structure) if c.get("parametre")]


def catalogue(t):
    """Fiches validées qui peuvent être ajoutées : une ligne par fiche, avec les paramètres qu'elle calcule."""
    from labo_referentiels.models import ParametreAnalytique

    deja = set(t.fiches.exclude(statut="ANNULEE").values_list("version__gabarit_id", flat=True))
    libelles = dict(ParametreAnalytique.objects.values_list("code", "libelle"))
    out = []
    for g in GabaritFiche.objects.filter(actif=True, versions__statut="VALIDEE").distinct().select_related("methode", "service").order_by("titre"):
        v = g.version_validee()
        params = parametres_du_gabarit(v)
        out.append({"gabarit": g.pk, "titre": g.titre, "code": g.code, "methode": g.methode.code if g.methode_id else None, "service": g.service.nom if g.service_id else None,
                    "parametres": [libelles.get(p, p) for p in params], "deja": g.pk in deja, "version": v.numero})
    return out


@transaction.atomic
def ajouter_parametre(t, user, gabarit):
    """Ajoute un bloc de calcul à la fiche de traitement : retrouve (ou crée, programme et démarre) l'analyse correspondante de l'échantillon,
    puis ouvre la fiche technique validée de la méthode."""
    from labo_reception import services as reception
    from labo_referentiels.models import ParametreAnalytique

    from . import services

    if t.fiches.filter(version__gabarit=gabarit).exclude(statut="ANNULEE").exists():
        raise _err(f"« {gabarit.titre} » figure déjà dans cette fiche de traitement.")
    version = gabarit.version_validee()
    if version is None or not gabarit.actif:
        raise _err("Cette fiche n'a aucune version validée.")
    e = t.echantillon
    if gabarit.methode_id is None:
        return services.creer_fiche(user, gabarit, None, t)
    a = e.analyses.filter(methode_id=gabarit.methode_id).exclude(statut__in=("ANNULEE", "TERMINEE")).order_by("-id").first()
    if a is None:
        codes = parametres_du_gabarit(version)
        parametre = ParametreAnalytique.objects.filter(code=codes[0]).first() if len(codes) == 1 else None
        a = reception.ajouter_analyse(e, user, {"methode": gabarit.methode, "parametre": parametre, "service": t.service or gabarit.service})
    if a.statut in ("A_PROGRAMMER", "PROGRAMMEE"):
        if a.technicien_id is None or a.statut == "A_PROGRAMMER":
            reception.programmer(a, user, a.technicien or user, a.service or t.service or gabarit.service, timezone.localdate())
        reception.demarrer(a, user)
    elif a.statut == "SUSPENDUE":
        raise _err(f"L'analyse « {a.libelle} » est suspendue : reprenez-la dans la programmation.")
    if a.statut != "EN_COURS":
        raise _err("L'analyse n'a pas pu être démarrée.")
    return services.creer_fiche(user, gabarit, a, t)


def maj_statut(t):
    actives = list(t.fiches.exclude(statut="ANNULEE").values_list("statut", flat=True))
    statut = "SOUMISE" if actives and all(s == "SOUMISE" for s in actives) else "EN_COURS"
    if statut != t.statut:
        t.statut = statut
        t.save(update_fields=["statut", "updated_at"])
    return t


def ajouter_piece(t, fichier, user, type_piece="PAILLASSE", legende=""):
    ext = os.path.splitext(fichier.name)[1].lower()
    if ext not in EXTENSIONS:
        raise _err("Formats acceptés : PDF, JPG, PNG, WEBP.", "fichier")
    if fichier.size > TAILLE_MAX:
        raise _err("Fichier trop volumineux (15 Mo maximum).", "fichier")
    if type_piece not in dict(PieceTraitement.TYPES):
        type_piece = "AUTRE"
    p = PieceTraitement.objects.create(traitement=t, type_piece=type_piece, fichier=fichier, nom_original=os.path.basename(fichier.name)[:255], taille=fichier.size,
                                       legende=(legende or "")[:255], ajoute_par=user)
    from .models import HistoriqueSaisie

    for f in t.fiches.filter(statut__in=FicheSaisie.MODIFIABLES):
        HistoriqueSaisie.objects.create(fiche=f, type_evenement="PIECE", libelle=f"{p.get_type_piece_display()} jointe à {t.numero} : {p.nom_original}", auteur=user)
    return p


def supprimer_piece(p, user):
    if p.traitement.fiches.filter(statut="SOUMISE").exists() and p.type_piece == "PAILLASSE":
        raise _err("La fiche de paillasse d'un traitement déjà soumis est conservée (traçabilité).")
    p.fichier.delete(save=False)
    p.delete()


@transaction.atomic
def verifier_transcription(t, user, conforme, remarque=""):
    """Le technicien confirme la transcription de la FET (client, échantillon, paramètres) ; une erreur ouvre une demande à la réception."""
    if conforme:
        t.transcription_verifiee_par, t.transcription_verifiee_le, t.transcription_remarque = user, timezone.now(), (remarque or "")[:500]
        t.save(update_fields=["transcription_verifiee_par", "transcription_verifiee_le", "transcription_remarque", "updated_at"])
        return t, None
    if not (remarque or "").strip():
        raise _err("Décrivez l'erreur relevée sur la fiche d'exécution des travaux.", "remarque")
    if t.fiche_travaux_id is None:
        raise _err("Cet échantillon n'est rattaché à aucune fiche d'exécution des travaux.")
    from labo_circuit.services import demander_complement

    t.transcription_verifiee_par, t.transcription_verifiee_le, t.transcription_remarque = None, None, remarque.strip()[:500]
    t.save(update_fields=["transcription_verifiee_par", "transcription_verifiee_le", "transcription_remarque", "updated_at"])
    d = demander_complement(user, t.fiche_travaux, {"type_demande": "ERREUR", "objet": f"Transcription de l'échantillon {t.echantillon.code_echantillon}",
                                                    "message": remarque.strip(), "service": t.service_id, "echantillon": t.echantillon_id})
    return t, d
