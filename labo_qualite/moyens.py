"""Lot A6 : état des équipements et des réactifs utilisés, blocage, consommation du stock, historique d'utilisation, alertes de péremption."""
from datetime import timedelta
from decimal import Decimal, InvalidOperation

from django.conf import settings
from django.db import transaction
from django.utils import timezone

from metrologie.models import Equipement
from notifications.models import notifier_admins, notifier_utilisateurs_par_role
from stock.models import Alerte, Lot, MouvementStock, SortieStock

from .models import UtilisationMoyen


def bloquant():
    """Un équipement ou un réactif non conforme bloque la soumission de la fiche (réglage LABO_MOYENS_NON_CONFORMES_BLOQUANTS, vrai par défaut)."""
    return getattr(settings, "LABO_MOYENS_NON_CONFORMES_BLOQUANTS", True)


def jours_alerte_peremption():
    """Délai d'alerte avant péremption d'un lot (réglage LABO_ALERTE_PEREMPTION_JOURS, 30 jours par défaut : à ajuster par le laboratoire)."""
    return int(getattr(settings, "LABO_ALERTE_PEREMPTION_JOURS", 30))


def etat_equipement(eq, jour=None):
    """Renvoie (motifs bloquants, alertes) pour un équipement à la date `jour`."""
    jour = jour or timezone.localdate()
    bloq, alertes = [], []
    if eq.statut != "OPERATIONNEL":
        bloq.append(f"{eq.code} : {eq.get_statut_display().lower()}")
    if eq.date_prochain_etalonnage and eq.date_prochain_etalonnage < jour:
        bloq.append(f"{eq.code} : étalonnage échu depuis le {eq.date_prochain_etalonnage:%d/%m/%Y}")
    elif eq.date_prochain_etalonnage is None:
        alertes.append(f"{eq.code} : date du prochain étalonnage non renseignée")
    panne = eq.pannes.filter(date_reparation__isnull=True).order_by("-date_panne").first()
    if panne:
        bloq.append(f"{eq.code} : panne déclarée le {panne.date_panne:%d/%m/%Y}, non réparée")
    retard = eq.maintenances_preventives.filter(statut="PLANIFIEE", date_realisee__isnull=True, date_prevue__lt=jour).order_by("date_prevue").first()
    if retard:
        alertes.append(f"{eq.code} : maintenance préventive prévue le {retard.date_prevue:%d/%m/%Y} non réalisée")
    return bloq, alertes


def etat_lot(lot, jour=None, quantite=None):
    """Renvoie (motifs bloquants, alertes) pour un lot de réactif ou de consommable."""
    jour = jour or timezone.localdate()
    nom = f"{lot.article.designation} lot {lot.numero_lot}"
    bloq, alertes = [], []
    if lot.date_peremption and lot.date_peremption < jour:
        bloq.append(f"{nom} : périmé depuis le {lot.date_peremption:%d/%m/%Y}")
    elif lot.date_peremption and lot.date_peremption <= jour + timedelta(days=jours_alerte_peremption()):
        alertes.append(f"{nom} : périme le {lot.date_peremption:%d/%m/%Y}")
    if lot.quarantaines.filter(levee=False).exists():
        bloq.append(f"{nom} : en quarantaine")
    if lot.quantite_restante <= 0:
        bloq.append(f"{nom} : épuisé")
    elif quantite is not None and float(quantite) > lot.quantite_restante:
        bloq.append(f"{nom} : quantité insuffisante ({lot.quantite_restante:g} {lot.unite} restant)")
    return bloq, alertes


def lire_reactif(v):
    """Valeur d'un champ REACTIF : identifiant du lot, ou {"lot": id, "quantite": "2.5"}. Renvoie (lot_id, quantité Decimal ou None)."""
    if isinstance(v, dict):
        lot, q = v.get("lot"), v.get("quantite")
    else:
        lot, q = v, None
    try:
        lot = int(lot) if lot not in (None, "") else None
    except (TypeError, ValueError):
        lot = None
    try:
        q = Decimal(str(q).replace(",", ".").strip()) if q not in (None, "") else None
    except InvalidOperation:
        q = None
    return lot, q


def controler(champ, valeur, jour=None, fiche=None):
    """Contrôle d'un champ EQUIPEMENT ou REACTIF d'une fiche : liste de (niveau, message).
    Pour une fiche rouverte, la quantité déjà consommée par cette fiche sur le lot est comptée comme disponible (elle sera recréditée)."""
    niveau = "ERREUR" if bloquant() else "ALERTE"
    if champ["type"] == "EQUIPEMENT":
        eq = Equipement.objects.filter(pk=valeur).first()
        if eq is None:
            return [("ERREUR", f"{champ['libelle']} : équipement introuvable.")]
        bloq, alertes = etat_equipement(eq, jour)
    else:
        lot_id, q = lire_reactif(valeur)
        lot = Lot.objects.filter(pk=lot_id).select_related("article").first() if lot_id else None
        if lot is None:
            return [("ERREUR", f"{champ['libelle']} : lot introuvable.")]
        if q is not None and q <= 0:
            return [("ERREUR", f"{champ['libelle']} : quantité utilisée invalide.")]
        dispo = q
        if q is not None and fiche is not None and fiche.pk:
            deja = sum((u.quantite or 0) for u in fiche.utilisations.filter(annulee=False, lot=lot))
            dispo = q - deja
        bloq, alertes = etat_lot(lot, jour, dispo)
    return [(niveau, m) for m in bloq] + [("ALERTE", m) for m in alertes]


# ---------------------------------------------------------------- Stock
def _alerte_stock(article):
    if article.quantite_stock <= 0:
        titre, type_alerte, niveau = f"Rupture - {article.designation}", "RUPTURE", "CRITIQUE"
    elif article.quantite_stock <= article.seuil_alerte:
        titre, type_alerte, niveau = f"Stock bas - {article.designation}", "STOCK_CRITIQUE", "CRITIQUE" if article.est_critique else "URGENT"
    else:
        return None
    a, cree = Alerte.objects.get_or_create(titre=titre, type_alerte=type_alerte, traitee=False, defaults={
        "message": f"Le stock de {article.designation} ({article.quantite_stock:g} {article.unite_mesure}) a atteint le seuil de réapprovisionnement ({article.seuil_alerte:g}).",
        "niveau_priorite": niveau})
    if cree:
        notifier_utilisateurs_par_role("GESTIONNAIRE", titre=titre, message=a.message, type_notification="ALERTE", priorite="HAUTE", lien="/app/moyens#reactifs")
    return a


def consommer(lot, quantite, user, motif, reference=""):
    """Sortie de stock « utilisation pour analyse » : met à jour le lot et l'article, trace le mouvement, alerte au seuil."""
    lot = Lot.objects.select_for_update().select_related("article").get(pk=lot.pk)
    article = lot.article
    q = float(quantite)
    avant = lot.quantite_restante
    sortie = SortieStock.objects.create(lot=lot, quantite=q, type_sortie="ANALYSE", motif=motif[:500], utilisateur=user, valide=True, valide_par=user, date_validation=timezone.now())
    lot.quantite_restante = avant - q
    lot.ouvert = True
    lot.save(update_fields=["quantite_restante", "ouvert"])
    article.quantite_stock -= q
    article.save(update_fields=["quantite_stock"])
    MouvementStock.objects.create(article=article, lot=lot, type_mouvement="SORTIE", quantite=q, quantite_avant=avant, quantite_apres=lot.quantite_restante,
                                  reference_document=(reference or sortie.numero_sortie)[:100], description=f"Utilisation pour analyse : {motif}"[:1000], sortie=sortie, utilisateur=user)
    _alerte_stock(article)
    return sortie


def recrediter(sortie, user, motif):
    """Annule la consommation d'une fiche corrigée : remet la quantité en stock et trace l'ajustement."""
    lot = Lot.objects.select_for_update().select_related("article").get(pk=sortie.lot_id)
    avant = lot.quantite_restante
    lot.quantite_restante = avant + sortie.quantite
    lot.save(update_fields=["quantite_restante"])
    lot.article.quantite_stock += sortie.quantite
    lot.article.save(update_fields=["quantite_stock"])
    MouvementStock.objects.create(article=lot.article, lot=lot, type_mouvement="AJUSTEMENT", quantite=sortie.quantite, quantite_avant=avant, quantite_apres=lot.quantite_restante,
                                  reference_document=sortie.numero_sortie, description=f"Annulation de l'utilisation : {motif}"[:1000], utilisateur=user)


@transaction.atomic
def enregistrer_utilisations(fiche, user):
    """À la soumission d'une fiche : trace les équipements et lots utilisés et décrémente le stock des quantités saisies.
    Une nouvelle soumission (après correction) remplace les utilisations précédentes et recrédite leur stock."""
    from labo_fiches.services import champs

    for u in fiche.utilisations.filter(annulee=False).select_related("sortie"):
        sortie = u.sortie
        if sortie:
            recrediter(sortie, user, f"correction de la fiche {fiche.numero}")
            u.etat = f"{u.etat} · sortie {sortie.numero_sortie} annulée (correction)"[:255]
        u.annulee, u.sortie = True, None
        u.save(update_fields=["annulee", "sortie", "etat"])
        if sortie:
            sortie.delete()
    jour = timezone.localdate()
    creees = []
    for c in champs(fiche.version.structure):
        v = fiche.valeurs.get(c["code"])
        if v in (None, "", {}) or c["type"] not in ("EQUIPEMENT", "REACTIF"):
            continue
        base = {"fiche": fiche, "analyse": fiche.analyse, "champ": c["code"], "technicien": fiche.technicien or user}
        if c["type"] == "EQUIPEMENT":
            eq = Equipement.objects.filter(pk=v).first()
            if eq:
                etat = f"Étalonnage valable jusqu'au {eq.date_prochain_etalonnage:%d/%m/%Y}" if eq.date_prochain_etalonnage else "Date d'étalonnage non renseignée"
                creees.append(UtilisationMoyen.objects.create(type_moyen="EQUIPEMENT", equipement=eq, etat=etat, **base))
            continue
        lot_id, q = lire_reactif(v)
        lot = Lot.objects.filter(pk=lot_id).select_related("article").first() if lot_id else None
        if lot is None:
            continue
        etat = f"Péremption {lot.date_peremption:%d/%m/%Y}" if lot.date_peremption else "Sans date de péremption"
        sortie = consommer(lot, q, user, f"fiche {fiche.numero}" + (f", {fiche.analyse.libelle} ({fiche.echantillon.code_echantillon})" if fiche.analyse_id and fiche.echantillon_id else ""), fiche.numero) if q else None
        creees.append(UtilisationMoyen.objects.create(type_moyen="LOT", lot=lot, quantite=q, unite=lot.unite, sortie=sortie, etat=etat, **base))
    return creees


def alerter_peremptions(jour=None):
    """Tâche quotidienne : alerte de péremption (lots périmés ou qui périment dans le délai d'alerte) et rappel des étalonnages échus."""
    jour = jour or timezone.localdate()
    limite = jour + timedelta(days=jours_alerte_peremption())
    nouvelles = 0
    for lot in Lot.objects.filter(quantite_restante__gt=0, date_peremption__isnull=False, date_peremption__lte=limite).select_related("article"):
        perime = lot.date_peremption < jour
        titre = f"{'Lot périmé' if perime else 'Péremption proche'} - {lot.article.designation} lot {lot.numero_lot}"
        _, cree = Alerte.objects.get_or_create(titre=titre, type_alerte="PEREMPTION", traitee=False, defaults={
            "message": f"{lot.article.designation}, lot {lot.numero_lot} ({lot.quantite_restante:g} {lot.unite}) : péremption le {lot.date_peremption:%d/%m/%Y}.",
            "niveau_priorite": "CRITIQUE" if perime else "AVERTISSEMENT"})
        nouvelles += int(cree)
    echus = Equipement.objects.filter(date_prochain_etalonnage__lt=jour).exclude(statut="HORS_SERVICE").count()
    if nouvelles or echus:
        msg = " · ".join(x for x in (f"{nouvelles} nouvelle(s) alerte(s) de péremption" if nouvelles else "", f"{echus} équipement(s) à l'étalonnage échu" if echus else "") if x)
        notifier_utilisateurs_par_role("GESTIONNAIRE", titre="Moyens du laboratoire à vérifier", message=msg, type_notification="ALERTE", priorite="HAUTE", lien="/app/moyens")
        notifier_admins(titre="Moyens du laboratoire à vérifier", message=msg, lien="/app/moyens")
    return {"alertes_peremption": nouvelles, "etalonnages_echus": echus}
