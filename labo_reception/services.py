"""Règles métier des lots A2 (réception des échantillons) et A3 (programmation des analyses)."""
from datetime import timedelta

from django.db import transaction
from django.db.models import Count, Q
from django.utils import timezone
from rest_framework.exceptions import ValidationError

from labo_referentiels import services as ref
from labo_referentiels.models import MethodeAnalyse, ParametreAnalytique
from notifications.models import creer_notification, notifier_admins, notifier_utilisateurs_par_role
from qualite.models import CompteurSequence, Echantillon, Essai

from .models import AnalyseDemandee, MouvementEchantillon, PieceEchantillon, ReceptionEchantillon

EXTENSIONS_PIECES = {".jpg", ".jpeg", ".png", ".webp", ".pdf"}
TAILLE_PIECE_MAX = 10 * 1024 * 1024
ROLES_TECHNIQUES = ("TECHNICIEN", "GESTIONNAIRE", "ADMIN")


# ---------------------------------------------------------------- Jours ouvrés
def ajouter_jours_ouvres(depart, n):
    """Ajoute n jours ouvrés (hors samedi et dimanche). Les jours fériés ne sont pas pris en compte : à cadrer avec le laboratoire."""
    jour = depart
    while n > 0:
        jour += timedelta(days=1)
        if jour.weekday() < 5:
            n -= 1
    return jour


# ---------------------------------------------------------------- Mouvements et réception
def journaliser_mouvement(e, type_mouvement, agent, vers="", service=None, commentaire="", de=None):
    return MouvementEchantillon.objects.create(echantillon=e, type_mouvement=type_mouvement, de_emplacement=e.emplacement_stockage if de is None else de, vers_emplacement=vers, service=service,
                                               agent=agent, commentaire=commentaire[:255])


def deplacer(e, user, type_mouvement, vers="", service=None, commentaire=""):
    if e.statut == "REJETE" and type_mouvement not in ("RESTITUTION", "ELIMINATION"):
        raise ValidationError({"detail": "Un échantillon refusé ne peut plus être que restitué au client ou éliminé."})
    if type_mouvement in ("STOCKAGE", "TRANSFERT", "RETOUR", "ANALYSE") and not (vers or service):
        raise ValidationError({"vers": "Indiquez l'emplacement ou le service de destination."})
    if type_mouvement in ("RESTITUTION", "ELIMINATION") and not (commentaire or "").strip():
        raise ValidationError({"commentaire": "Précisez le motif ou la référence de la décharge."})
    if type_mouvement not in dict(MouvementEchantillon.TYPES) or type_mouvement in ("RECEPTION", "REFUS"):
        raise ValidationError({"type_mouvement": "Type de mouvement non autorisé ici."})
    m = journaliser_mouvement(e, type_mouvement, user, vers, service, commentaire)
    if type_mouvement in ("STOCKAGE", "TRANSFERT", "RETOUR"):
        e.emplacement_stockage = vers or (service.nom if service else "")
        e.save(update_fields=["emplacement_stockage", "updated_at"])
    elif type_mouvement in ("RESTITUTION", "ELIMINATION"):
        e.emplacement_stockage = ""
        e.save(update_fields=["emplacement_stockage", "updated_at"])
    return m


def _verifier_paiement(demande):
    if demande is not None:
        from facturation.travaux import MESSAGE_BLOQUE

        facture = demande.facture
        if not (facture and facture.travaux_autorises):
            raise ValidationError({"detail": MESSAGE_BLOQUE})


@transaction.atomic
def recevoir(user, d):
    """Réceptionne un échantillon : fiche, contrôle de conformité, décision, mouvement de réception et analyses demandées. `d` : données validées par l'API."""
    controles = {c: d.get(c) for c in ReceptionEchantillon.CONTROLES}
    decision = d.get("decision") or "ACCEPTE"
    if decision not in dict(ReceptionEchantillon.DECISIONS):
        raise ValidationError({"decision": "Décision inconnue."})
    non_conformes = [c for c, v in controles.items() if v is False]
    if decision == "ACCEPTE" and non_conformes:
        raise ValidationError({"decision": "Le contrôle révèle des non-conformités : acceptez l'échantillon sous réserve (en précisant les réserves) ou refusez-le."})
    if decision == "SOUS_RESERVE" and not (d.get("observations") or "").strip():
        raise ValidationError({"observations": "Précisez les réserves émises sur l'échantillon."})
    if decision == "REFUSE" and not (d.get("motif_refus") or "").strip():
        raise ValidationError({"motif_refus": "Indiquez le motif du refus."})
    if not (d.get("designation") or "").strip():
        raise ValidationError({"designation": "Désignation de l'échantillon requise."})
    demande = d.get("demande")
    _verifier_paiement(demande)
    refuse = decision == "REFUSE"
    e = Echantillon.objects.create(designation=d["designation"].strip()[:255], type_echantillon=(d.get("type_echantillon") or "")[:100], quantite=(d.get("quantite") or "")[:100], demande=demande,
                                   statut="REJETE" if refuse else "RECEPTIONNE", date_reception=timezone.localdate(), date_heure_arrivee=timezone.now(), lieu_prelevement=(d.get("provenance") or "")[:255],
                                   prelevement_par=(d.get("prelevement_par") or "")[:255], date_prelevement=d.get("date_prelevement"), numero_lot=(d.get("numero_lot") or "")[:100],
                                   etat=d.get("etat") or [], etat_precision=(d.get("etat_precision") or "")[:255], description=d.get("description") or "",
                                   emplacement_stockage="" if refuse else (d.get("emplacement") or "")[:255])
    r = ReceptionEchantillon.objects.create(echantillon=e, matrice=d.get("matrice"), receptionnaire=user, conditionnement=(d.get("conditionnement") or "")[:160], decision=decision,
                                            observations=d.get("observations") or "", motif_refus=d.get("motif_refus") or "", refuse_le=timezone.now() if refuse else None,
                                            refuse_par=user if refuse else None, **controles)
    journaliser_mouvement(e, "RECEPTION", user, e.emplacement_stockage, commentaire="Réception au laboratoire", de="")
    if refuse:
        journaliser_mouvement(e, "REFUS", user, commentaire=r.motif_refus, de="")
        notifier_admins(titre=f"Échantillon refusé : {e.code_echantillon}", message=r.motif_refus[:200], type_notification="ECHANTILLON", priorite="HAUTE", lien="/app/echantillons/registre")
        return e
    if e.emplacement_stockage:
        journaliser_mouvement(e, "STOCKAGE", user, e.emplacement_stockage, de="")
    if demande is not None and demande.statut == "EN_ATTENTE_ECHANTILLONS":
        demande.statut = "ECHANTILLONS_RECUS"
        demande.date_depot_echantillons = timezone.localdate()
        demande.save(update_fields=["statut", "date_depot_echantillons"])
    for a in d.get("analyses") or []:
        ajouter_analyse(e, user, a)
    return e


@transaction.atomic
def refuser(e, user, motif):
    if e.statut == "REJETE":
        raise ValidationError({"detail": "Cet échantillon est déjà refusé."})
    if not (motif or "").strip():
        raise ValidationError({"motif": "Indiquez le motif du refus."})
    if e.analyses.filter(statut__in=("EN_COURS", "TERMINEE")).exists():
        raise ValidationError({"detail": "Des analyses ont déjà commencé sur cet échantillon : il ne peut plus être refusé (ouvrez une non-conformité)."})
    r, _ = ReceptionEchantillon.objects.get_or_create(echantillon=e, defaults={"receptionnaire": user})
    r.decision, r.motif_refus, r.refuse_le, r.refuse_par = "REFUSE", motif.strip(), timezone.now(), user
    r.save()
    e.analyses.filter(statut__in=AnalyseDemandee.OUVERTES).update(statut="ANNULEE", motif_suspension="Échantillon refusé")
    e.statut = "REJETE"
    e.save(update_fields=["statut", "updated_at"])
    journaliser_mouvement(e, "REFUS", user, commentaire=motif.strip())
    return e


def informer_client(e, user):
    r = getattr(e, "reception", None)
    if r is None or r.decision != "REFUSE":
        raise ValidationError({"detail": "Seul un échantillon refusé donne lieu à une information du client."})
    if r.client_informe_le:
        raise ValidationError({"detail": "Le client a déjà été informé."})
    client = e.demande.client if e.demande_id and getattr(e.demande, "client", None) else None
    if client is not None:
        creer_notification(user=client, titre=f"Échantillon non accepté : {e.designation}", message=f"Votre échantillon n'a pas pu être pris en charge. Motif : {r.motif_refus}",
                           type_notification="ECHANTILLON", priorite="HAUTE", lien="/devis/demandes")
    r.client_informe_le, r.client_informe_par = timezone.now(), user
    r.save(update_fields=["client_informe_le", "client_informe_par"])
    return {"notifie": client is not None}


# ---------------------------------------------------------------- Pièces jointes
def ajouter_piece(e, fichier, type_piece, legende, user):
    import os

    ext = os.path.splitext(fichier.name or "")[1].lower()
    if ext not in EXTENSIONS_PIECES:
        raise ValidationError({"fichier": "Formats acceptés : photographies (jpg, png, webp) et PDF."})
    if fichier.size > TAILLE_PIECE_MAX:
        raise ValidationError({"fichier": "Fichier trop volumineux (maximum 10 Mo)."})
    if type_piece not in dict(PieceEchantillon.TYPES):
        raise ValidationError({"type_piece": "Type de pièce inconnu."})
    if type_piece == "PHOTO" and ext == ".pdf":
        raise ValidationError({"fichier": "Une photographie est une image : joignez le PDF comme autre pièce."})
    return PieceEchantillon.objects.create(echantillon=e, type_piece=type_piece, fichier=fichier, nom_original=(fichier.name or "")[:255], taille=fichier.size, legende=(legende or "")[:255], ajoute_par=user)


# ---------------------------------------------------------------- Analyses demandées
def _technicien_valide(u):
    from clients.models import ClientProfile

    return ClientProfile.objects.filter(user=u, role__in=ROLES_TECHNIQUES).exists()


def ajouter_analyse(e, user, a, complement_de=None, motif_complement=""):
    """Ajoute une analyse du catalogue (méthode ou paramètre) à l'échantillon."""
    if e.statut in ("REJETE", "ARCHIVE"):
        raise ValidationError({"detail": "Aucune analyse ne peut être ajoutée à un échantillon refusé ou archivé."})
    methode, parametre = a.get("methode"), a.get("parametre")
    if isinstance(methode, int):
        methode = MethodeAnalyse.objects.filter(pk=methode, actif=True).first()
    if isinstance(parametre, int):
        parametre = ParametreAnalytique.objects.filter(pk=parametre, actif=True).first()
    if methode is None and parametre is None:
        raise ValidationError({"detail": "Choisissez une méthode ou un paramètre du catalogue."})
    if complement_de is not None and not (motif_complement or "").strip():
        raise ValidationError({"motif_complement": "Indiquez pourquoi cette analyse complémentaire est demandée."})
    libelle = a.get("libelle") or (f"{methode.code} · {methode.intitule}" if methode else parametre.libelle)
    deja = e.analyses.filter(methode=methode, parametre=parametre, statut__in=AnalyseDemandee.OUVERTES + ("TERMINEE",)).exists()
    if deja and complement_de is None:
        raise ValidationError({"detail": f"« {libelle} » est déjà demandée pour cet échantillon."})
    service = a.get("service")
    return AnalyseDemandee.objects.create(echantillon=e, methode=methode, parametre=parametre, libelle=libelle[:255], service=service, priorite=a.get("priorite") or "NORMALE",
                                          complementaire=complement_de is not None, origine=complement_de, motif_complement=(motif_complement or "")[:255], cree_par=user)


def programmer(a, user, technicien=None, service=None, date_prevue=None, date_limite=None, delai_jours_ouvres=None, priorite=None):
    if a.statut not in ("A_PROGRAMMER", "PROGRAMMEE"):
        raise ValidationError({"detail": "Seule une analyse à programmer ou déjà programmée peut être replanifiée."})
    if a.echantillon.statut == "REJETE":
        raise ValidationError({"detail": "L'échantillon a été refusé."})
    if technicien is not None and not _technicien_valide(technicien):
        raise ValidationError({"technicien": "Cet agent n'est pas du personnel technique du laboratoire."})
    prevue = date_prevue or a.date_prevue or timezone.localdate()
    if delai_jours_ouvres is not None:
        try:
            n = int(delai_jours_ouvres)
        except (TypeError, ValueError):
            raise ValidationError({"delai_jours_ouvres": "Nombre de jours invalide."})
        if n < 0:
            raise ValidationError({"delai_jours_ouvres": "Le délai ne peut pas être négatif."})
        date_limite = ajouter_jours_ouvres(prevue, n)
    limite = date_limite or a.date_limite
    if limite and limite < prevue:
        raise ValidationError({"date_limite": "Le délai à respecter précède la date de programmation."})
    if priorite and priorite not in dict(AnalyseDemandee.PRIORITES):
        raise ValidationError({"priorite": "Priorité inconnue."})
    a.technicien = technicien or a.technicien
    a.service = service or a.service
    a.date_prevue, a.date_limite, a.priorite = prevue, limite, priorite or a.priorite
    if a.technicien is None:
        raise ValidationError({"technicien": "Affectez un technicien pour programmer l'analyse."})
    a.statut, a.derniere_alerte = "PROGRAMMEE", None
    a.save()
    if a.technicien_id and a.technicien_id != getattr(user, "pk", None):
        creer_notification(user=a.technicien, titre=f"Analyse programmée : {a.libelle}", message=f"Échantillon {a.echantillon.code_echantillon}, prévue le {a.date_prevue:%d/%m/%Y}"
                           + (f", à rendre avant le {a.date_limite:%d/%m/%Y}" if a.date_limite else ""), type_notification="ESSAI", priorite="HAUTE" if a.priorite == "URGENTE" else "NORMALE", lien="/app/programmation")
    return a


def _normes(methode):
    v = ref.version_en_vigueur(methode) if methode else None
    return ", ".join(n.reference for n in v.normes.all()) if v else ""


@transaction.atomic
def demarrer(a, user):
    if a.statut not in ("A_PROGRAMMER", "PROGRAMMEE"):
        raise ValidationError({"detail": "Seule une analyse programmée peut être démarrée."})
    if a.echantillon.statut in ("REJETE", "ARCHIVE"):
        raise ValidationError({"detail": "L'échantillon a été refusé ou archivé."})
    if a.methode_id and ref.version_en_vigueur(a.methode) is None:
        raise ValidationError({"detail": f"La méthode {a.methode.code} n'a aucune version validée en vigueur : faites valider sa version avant de l'utiliser."})
    if a.technicien_id is None:
        if not _technicien_valide(user):
            raise ValidationError({"technicien": "Affectez un technicien avant de démarrer l'analyse."})
        a.technicien = user
    jour = timezone.localdate()
    annee = jour.year
    essai = Essai.objects.create(numero=f"ESS-{annee}-{CompteurSequence.suivant(f'ESSAI-{annee}'):04d}", type_essai=a.libelle[:100], echantillon=a.echantillon, laboratoire=a.service,
                                 statut="EN_COURS", date_debut=jour, date_fin_prevue=a.date_limite, technicien=(a.technicien.get_full_name() or a.technicien.username)[:255], technicien_user=a.technicien,
                                 urgent=a.priorite == "URGENTE", norme=_normes(a.methode)[:255])
    a.essai, a.statut, a.date_debut = essai, "EN_COURS", jour
    a.save()
    e = a.echantillon
    if e.statut in ("RECEPTIONNE", "EN_ATTENTE"):
        e.statut = "EN_ANALYSE"
        e.save(update_fields=["statut", "updated_at"])
    journaliser_mouvement(e, "ANALYSE", user, vers=a.service.nom if a.service else "", service=a.service, commentaire=f"Analyse : {a.libelle}"[:255])
    return a


def suspendre(a, user, motif):
    if a.statut not in ("PROGRAMMEE", "EN_COURS"):
        raise ValidationError({"detail": "Seule une analyse programmée ou en cours peut être suspendue."})
    if not (motif or "").strip():
        raise ValidationError({"motif": "Indiquez le motif de la suspension."})
    a.statut, a.motif_suspension, a.suspendue_le = "SUSPENDUE", motif.strip()[:255], timezone.localdate()
    a.save()
    return a


def reprendre(a, user):
    if a.statut != "SUSPENDUE":
        raise ValidationError({"detail": "Seule une analyse suspendue peut être reprise."})
    a.statut = "EN_COURS" if (a.essai_id and a.date_debut) else "PROGRAMMEE"
    a.motif_suspension = ""
    a.save()
    return a


@transaction.atomic
def terminer(a, user):
    if a.statut != "EN_COURS":
        raise ValidationError({"detail": "Seule une analyse en cours peut être terminée."})
    jour = timezone.localdate()
    a.statut, a.date_fin = "TERMINEE", jour
    a.save()
    if a.essai_id:
        Essai.objects.filter(pk=a.essai_id).update(statut="TERMINE", date_fin=jour)
    e = a.echantillon
    if not e.analyses.filter(statut__in=AnalyseDemandee.OUVERTES).exists() and e.analyses.filter(statut="TERMINEE").exists():
        e.statut = "TERMINE"
        e.save(update_fields=["statut", "updated_at"])
    return a


@transaction.atomic
def annuler(a, user, motif):
    if a.statut not in AnalyseDemandee.OUVERTES:
        raise ValidationError({"detail": "Cette analyse n'est plus annulable."})
    if not (motif or "").strip():
        raise ValidationError({"motif": "Indiquez le motif de l'annulation."})
    a.statut, a.motif_suspension = "ANNULEE", motif.strip()[:255]
    a.save()
    if a.essai_id:
        Essai.objects.filter(pk=a.essai_id).update(statut="ANNULE")
    return a


# ---------------------------------------------------------------- Charge de travail, retards et alertes
def charge():
    """Charge de travail : analyses ouvertes par technicien et par service."""
    ouvertes = AnalyseDemandee.objects.filter(statut__in=AnalyseDemandee.OUVERTES)
    jour = timezone.localdate()
    par_tech = ouvertes.filter(technicien__isnull=False).values("technicien", "technicien__first_name", "technicien__last_name", "technicien__username").annotate(
        total=Count("id"), en_cours=Count("id", filter=Q(statut="EN_COURS")), urgentes=Count("id", filter=Q(priorite="URGENTE")), en_retard=Count("id", filter=Q(date_limite__lt=jour)))
    par_service = ouvertes.values("service", "service__nom").annotate(total=Count("id"), en_retard=Count("id", filter=Q(date_limite__lt=jour)), a_programmer=Count("id", filter=Q(statut="A_PROGRAMMER")))
    return {"techniciens": [{"id": t["technicien"], "nom": (f"{t['technicien__first_name']} {t['technicien__last_name']}".strip() or t["technicien__username"]), "total": t["total"], "en_cours": t["en_cours"],
                             "urgentes": t["urgentes"], "en_retard": t["en_retard"]} for t in par_tech],
            "services": [{"id": s["service"], "nom": s["service__nom"] or "Sans service", "total": s["total"], "en_retard": s["en_retard"], "a_programmer": s["a_programmer"]} for s in par_service],
            "sans_technicien": ouvertes.filter(technicien__isnull=True).count()}


def alerter_retards(jour=None):
    """Alerte, une fois par jour et par analyse, sur les analyses en retard et sur celles qui arrivent à échéance demain. Retourne les compteurs."""
    jour = jour or timezone.localdate()
    demain = ajouter_jours_ouvres(jour, 1)
    base = AnalyseDemandee.objects.filter(statut__in=AnalyseDemandee.OUVERTES).exclude(derniere_alerte=jour).select_related("echantillon", "technicien")
    retard, proches = list(base.filter(date_limite__lt=jour)), list(base.filter(date_limite__gte=jour, date_limite__lte=demain))
    par_tech = {}
    for a, kind in [(x, "retard") for x in retard] + [(x, "proche") for x in proches]:
        if a.technicien_id:
            par_tech.setdefault(a.technicien, {"retard": [], "proche": []})[kind].append(a)
    for u, d in par_tech.items():
        corps = []
        if d["retard"]:
            corps.append(f"{len(d['retard'])} analyse(s) en retard : " + ", ".join(f"{x.libelle} ({x.echantillon.code_echantillon})" for x in d["retard"][:5]))
        if d["proche"]:
            corps.append(f"{len(d['proche'])} analyse(s) à rendre au plus tard demain")
        creer_notification(user=u, titre="Analyses à traiter en priorité", message=" · ".join(corps), type_notification="ESSAI", priorite="HAUTE" if d["retard"] else "NORMALE", lien="/app/programmation")
    if retard:
        msg = f"{len(retard)} analyse(s) en retard dans le laboratoire"
        notifier_admins(titre="Analyses en retard", message=msg, type_notification="ALERTE", priorite="HAUTE", lien="/app/programmation")
        notifier_utilisateurs_par_role("GESTIONNAIRE", titre="Analyses en retard", message=msg, type_notification="ALERTE", priorite="HAUTE", lien="/app/programmation")
    AnalyseDemandee.objects.filter(pk__in=[a.pk for a in retard + proches]).update(derniere_alerte=jour)
    return {"en_retard": len(retard), "a_echeance_proche": len(proches)}


# ---------------------------------------------------------------- Analyses créées à partir de la fiche d'exécution des travaux
def _norm(texte):
    import re
    import unicodedata

    t = unicodedata.normalize("NFKD", texte or "").encode("ascii", "ignore").decode().lower()
    t = re.sub(r"\([^)]*\)", " ", t)
    return " ".join(re.sub(r"[^a-z0-9]+", " ", t).split())


def _termes(texte):
    import re

    return [x.strip() for x in re.split(r"[,;/\n+]|\bet\b", texte or "") if x and x.strip()]


def reconnaitre_parametres(texte):
    """Rapproche les paramètres écrits sur la FET (texte libre) du catalogue : code ou libellé d'un paramètre, code ou intitulé d'une méthode.
    Rapprochement exact (sans accents ni ponctuation, pluriel toléré) : un terme ambigu ou inconnu est signalé, jamais deviné."""
    index_p, index_m = {}, {}
    for p in ParametreAnalytique.objects.filter(actif=True):
        for cle in (_norm(p.code), _norm(p.libelle)):
            index_p.setdefault(cle, p)
    for m in MethodeAnalyse.objects.filter(actif=True):
        for cle in (_norm(m.code), _norm(m.intitule)):
            index_m.setdefault(cle, m)
    trouves, inconnus = [], []
    for terme in _termes(texte):
        n = _norm(terme)
        cand = [n, n[:-1] if n.endswith("s") else n]
        p = next((index_p[c] for c in cand if c in index_p), None)
        m = None if p else next((index_m[c] for c in cand if c in index_m), None)
        if p or m:
            trouves.append((m, p, terme))
        else:
            inconnus.append(terme)
    return trouves, inconnus


def _methode_validee(parametre, services):
    """Méthode validée couvrant le paramètre, pour un des services concernés ; None si aucune ou plusieurs (le chef de service choisira)."""
    cands = []
    for m in MethodeAnalyse.objects.filter(actif=True).prefetch_related("laboratoires"):
        v = ref.version_en_vigueur(m)
        if v and v.parametres.filter(parametre=parametre).exists():
            labs = set(m.laboratoires.values_list("pk", flat=True))
            if not labs or not services or labs & {s.pk for s in services}:
                cands.append(m)
    return cands[0] if len(cands) == 1 else None


@transaction.atomic
def creer_analyses_depuis_fet(fiche, user):
    """À la transmission de la FET : une analyse par échantillon et par paramètre demandé, rattachée au service concerné et prête à programmer.
    Les paramètres viennent de la FET ; à défaut, des prestations du devis. Les termes non reconnus sont signalés au chef de service."""
    creees, non_reconnus = 0, []
    for e in fiche.echantillons.prefetch_related("laboratoires"):
        services = list(e.laboratoires.all())
        texte = e.parametres
        if not (texte or "").strip():
            devis = getattr(getattr(e, "demande", None), "demande_devis", None)
            texte = ", ".join(x.nom for x in devis.echantillons_prevus.all()) if devis else ""
        trouves, inconnus = reconnaitre_parametres(texte)
        non_reconnus += [f"{e.code_echantillon} : {t}" for t in inconnus]
        for m, p, _terme in trouves:
            if m is None:
                m = _methode_validee(p, services)
            labs_m = set(m.laboratoires.values_list("pk", flat=True)) if m else set()
            service = next((s for s in services if s.pk in labs_m), None) or (services[0] if len(services) == 1 else None)
            existe = e.analyses.exclude(statut="ANNULEE").filter(Q(methode=m, parametre=p) | (Q(parametre=p) if p else Q(methode=m, parametre__isnull=True))).exists()
            if existe:
                continue
            libelle = (f"{p.libelle} ({m.code})" if p and m else (p.libelle if p else f"{m.code} · {m.intitule}"))
            AnalyseDemandee.objects.create(echantillon=e, methode=m, parametre=p, libelle=libelle[:255], service=service, cree_par=user)
            creees += 1
    return {"creees": creees, "non_reconnus": non_reconnus}
