"""Règles métier du Lot 9. Valorisation au coût moyen pondéré (CMUP) par article et par magasin ; sorties de lots par péremption la plus proche (FEFO)."""
from datetime import date, timedelta
from decimal import ROUND_HALF_UP, Decimal

from django.db import transaction
from django.db.models import Case, Count, DecimalField, F, IntegerField, Q, Sum, Value, When
from django.utils import timezone
from rest_framework.exceptions import ValidationError

from referentiels.permissions import est_encadrement_finance, est_membre_finance
from referentiels.services import get_parametre

from .models import (
    ArticleStock, BonEntree, BonSortie, BonTransfert, CategorieStock, DemandeAppro, InventaireMagasin, LigneBonEntree, LigneBonSortie, LigneBonTransfert,
    LigneDemandeAppro, LigneInventaireMagasin, LotStock, Magasin, MouvementStock, NiveauStock,
)

D0 = Decimal("0")
CENT = Decimal("0.01")
QTE = Decimal("0.001")


def q2(x):
    return Decimal(x).quantize(CENT, rounding=ROUND_HALF_UP)


def qq(x):
    return Decimal(str(x)).quantize(QTE, rounding=ROUND_HALF_UP)


def fmt(x):
    return f"{Decimal(x):,.0f}".replace(",", " ") + " FCFA"


def _jour(v):
    if not v:
        return timezone.localdate()
    return v if isinstance(v, date) else date.fromisoformat(str(v))


def numeroter(obj, prefixe, champ="numero"):
    setattr(obj, champ, f"{prefixe}-{timezone.localdate().year}-{obj.pk:05d}")
    obj.save(update_fields=[champ])
    return obj


# ---------------------------------------------------------------- Droits
def gere_magasin(user, magasin):
    """Gestionnaire d'un magasin : encadrement du pôle financier, responsable ou agent du magasin."""
    if not (user and user.is_authenticated):
        return False
    if est_encadrement_finance(user):
        return True
    return bool(magasin and (magasin.responsable_id == user.pk or magasin.agents.filter(pk=user.pk).exists()))


def exiger_gestionnaire(user, magasin):
    if not gere_magasin(user, magasin):
        raise ValidationError({"detail": f"Vous n'êtes pas gestionnaire du magasin {magasin.nom}."})


def magasins_geres(user):
    if est_encadrement_finance(user):
        return list(Magasin.objects.filter(actif=True).values_list("pk", flat=True))
    return list(Magasin.objects.filter(Q(responsable=user) | Q(agents=user)).distinct().values_list("pk", flat=True))


def acces(user):
    p = getattr(user, "profile", None)
    return {
        "membre_finance": est_membre_finance(user), "ecriture_finance": est_encadrement_finance(user), "magasins": magasins_geres(user),
        "gestionnaire": bool(magasins_geres(user)), "direction": p.direction_id if p else None,
        "responsable": bool(p and p.role in ("DIRECTEUR", "SOUS_DIRECTEUR", "CHEF_SERVICE") and p.direction_id),
    }


# ---------------------------------------------------------------- Mouvements élémentaires
def niveau(magasin, article, verrou=False):
    qs = NiveauStock.objects.select_for_update() if verrou else NiveauStock.objects
    n = qs.filter(magasin=magasin, article=article).first()
    if n is None:
        n = NiveauStock.objects.create(magasin=magasin, article=article)
        if verrou:
            n = NiveauStock.objects.select_for_update().get(pk=n.pk)
    return n


def _journal(type_mouvement, sens, n, jour, quantite, cout, valeur, doc, user, lot=None, direction=None):
    return MouvementStock.objects.create(
        date_mouvement=jour, type_mouvement=type_mouvement, sens=sens, magasin=n.magasin, article=n.article, lot=lot, quantite=quantite, cout_unitaire=cout, valeur=valeur,
        quantite_apres=n.quantite, valeur_apres=n.valeur, document_type=doc[0] if doc else "", document_id=doc[1] if doc else None, document_numero=doc[2] if doc else "",
        direction=direction, par=user)


def entrer(magasin, article, quantite, cout, jour, doc, user, numero_lot="", date_peremption=None, type_mouvement="ENTREE"):
    quantite, cout = qq(quantite), Decimal(cout)
    if quantite <= 0:
        raise ValidationError({"quantite": "La quantité doit être strictement positive."})
    if cout < 0:
        raise ValidationError({"cout_unitaire": "Coût invalide."})
    cat = article.categorie
    lot = None
    if cat.gere_par_lots:
        if not (numero_lot or "").strip():
            raise ValidationError({"detail": f"{article.designation} : le numéro de lot est obligatoire."})
        if cat.peremption_obligatoire and not date_peremption:
            raise ValidationError({"detail": f"{article.designation} : la date de péremption est obligatoire."})
        lot = LotStock.objects.select_for_update().filter(magasin=magasin, article=article, numero_lot=numero_lot).first()
        if lot is None:
            lot = LotStock.objects.create(magasin=magasin, article=article, numero_lot=numero_lot, date_reception=jour, date_peremption=date_peremption, quantite_initiale=quantite,
                                          quantite=quantite, cout_unitaire=cout)
        else:
            if date_peremption and lot.date_peremption and lot.date_peremption != date_peremption:
                raise ValidationError({"detail": f"Le lot {numero_lot} existe déjà avec une autre date de péremption."})
            lot.quantite += quantite
            lot.quantite_initiale += quantite
            lot.statut = "ACTIF" if lot.statut == "EPUISE" else lot.statut
            lot.save()
    n = niveau(magasin, article, verrou=True)
    valeur = q2(quantite * cout)
    n.quantite += quantite
    n.valeur += valeur
    n.save()
    return _journal(type_mouvement, 1, n, jour, quantite, cout, valeur, doc, user, lot)


def _lots_disponibles(magasin, article, jour, avec_perimes=False, lot=None):
    qs = LotStock.objects.select_for_update().filter(magasin=magasin, article=article, quantite__gt=0)
    if lot is not None:
        return list(qs.filter(pk=lot.pk))
    qs = qs.exclude(statut="QUARANTAINE")
    if not avec_perimes:
        qs = qs.filter(Q(date_peremption__isnull=True) | Q(date_peremption__gte=jour))
    return list(qs.order_by(F("date_peremption").asc(nulls_last=True), "date_reception", "id"))


def sortir(magasin, article, quantite, jour, doc, user, type_mouvement="SORTIE", direction=None, avec_perimes=False, lot=None):
    """Sort `quantite` au coût moyen ; retourne la valeur sortie et la liste des (lot, quantité, coût, valeur)."""
    quantite = qq(quantite)
    if quantite <= 0:
        raise ValidationError({"quantite": "La quantité doit être strictement positive."})
    n = niveau(magasin, article, verrou=True)
    if quantite > n.quantite:
        raise ValidationError({"detail": f"Stock insuffisant pour {article.designation} dans {magasin.nom} : {n.quantite} disponible(s), {quantite} demandé(s)."})
    cmup = n.cout_moyen
    valeur_totale = n.valeur if quantite == n.quantite else q2(quantite * cmup)
    parts = []
    if article.gere_par_lots:
        restant = quantite
        for l in _lots_disponibles(magasin, article, jour, avec_perimes, lot):
            prise = min(l.quantite, restant)
            parts.append((l, prise))
            restant -= prise
            if restant <= 0:
                break
        if restant > 0:
            raise ValidationError({"detail": f"{article.designation} : seulement {quantite - restant} utilisable(s) (lots périmés ou en quarantaine exclus), {quantite} demandé(s)."})
    else:
        parts = [(None, quantite)]
    sorties, deja = [], D0
    for i, (l, prise) in enumerate(parts):
        valeur = (valeur_totale - deja) if i == len(parts) - 1 else q2(valeur_totale * prise / quantite)
        deja += valeur
        if l is not None:
            l.quantite -= prise
            if l.quantite == 0:
                l.statut = "EPUISE"
            l.save()
        n.quantite -= prise
        n.valeur -= valeur
        n.save()
        _journal(type_mouvement, -1, n, jour, prise, (valeur / prise) if prise else D0, valeur, doc, user, l, direction)
        sorties.append((l, prise, (valeur / prise) if prise else D0, valeur))
    return valeur_totale, sorties


# ---------------------------------------------------------------- Catalogue
def creer_article(**c):
    if not (c.get("designation") or "").strip() or not c.get("categorie"):
        raise ValidationError({"detail": "Désignation et catégorie obligatoires."})
    a = ArticleStock.objects.create(**c)
    a.reference = f"ART-{a.categorie.code}-{a.pk:05d}"
    a.save(update_fields=["reference"])
    return a


# ---------------------------------------------------------------- Bons d'entrée
@transaction.atomic
def creer_bon_entree(user, magasin, lignes, date_entree=None, origine="ACHAT", fournisseur=None, reference_bl="", dossier_depense=None, marche=None, observation=""):
    exiger_gestionnaire(user, magasin)
    if not magasin.actif:
        raise ValidationError({"detail": "Ce magasin est inactif."})
    if not lignes:
        raise ValidationError({"detail": "Ajoutez au moins une ligne."})
    if origine == "ACHAT" and fournisseur is None:
        raise ValidationError({"fournisseur": "Le fournisseur est obligatoire pour une entrée d'achat."})
    bon = BonEntree.objects.create(magasin=magasin, date_entree=_jour(date_entree), origine=origine, fournisseur=fournisseur, reference_bl=reference_bl, dossier_depense=dossier_depense,
                                   marche=marche, observation=observation, cree_par=user)
    numeroter(bon, "BE")
    for l in lignes:
        LigneBonEntree.objects.create(bon=bon, article=l["article"], quantite=l["quantite"], cout_unitaire=l.get("cout_unitaire") or l["article"].prix_reference,
                                      numero_lot=l.get("numero_lot", ""), date_peremption=l.get("date_peremption") or None)
    return bon


@transaction.atomic
def valider_bon_entree(bon, user):
    if bon.statut != "BROUILLON":
        raise ValidationError({"detail": "Seul un brouillon peut être validé."})
    exiger_gestionnaire(user, bon.magasin)
    if bon.origine == "ACHAT" and bon.cree_par_id == user.pk:
        raise ValidationError({"detail": "Une entrée d'achat est validée par un autre gestionnaire que celui qui l'a saisie."})
    if bon.marche_id:
        c = getattr(bon.marche, "contrat", None)
        if c is None or (bon.fournisseur_id and c.fournisseur_id != bon.fournisseur_id):
            raise ValidationError({"detail": "Le fournisseur de l'entrée n'est pas l'attributaire du marché indiqué."})
    jour = bon.date_entree
    for l in bon.lignes.select_related("article", "article__categorie"):
        entrer(bon.magasin, l.article, l.quantite, l.cout_unitaire, jour, ("BON_ENTREE", bon.pk, bon.numero), user, l.numero_lot, l.date_peremption)
    bon.statut, bon.valide_par, bon.valide_le = "VALIDE", user, timezone.now()
    bon.save()
    return bon


def annuler_bon(bon, user):
    if bon.statut != "BROUILLON":
        raise ValidationError({"detail": "Seul un brouillon peut être annulé (un bon validé se corrige par un ajustement d'inventaire)."})
    exiger_gestionnaire(user, bon.magasin if hasattr(bon, "magasin") else bon.magasin_source)
    bon.statut = "ANNULE"
    bon.save(update_fields=["statut"])
    return bon


# ---------------------------------------------------------------- Bons de sortie
@transaction.atomic
def creer_bon_sortie(user, magasin, lignes, date_sortie=None, motif="CONSOMMATION", direction=None, service=None, beneficiaire="", demande=None, observation=""):
    exiger_gestionnaire(user, magasin)
    if not lignes:
        raise ValidationError({"detail": "Ajoutez au moins une ligne."})
    if motif == "CONSOMMATION" and direction is None:
        raise ValidationError({"direction": "Indiquez le service bénéficiaire."})
    bon = BonSortie.objects.create(magasin=magasin, date_sortie=_jour(date_sortie), motif=motif, direction=direction, service=service, beneficiaire=beneficiaire, demande=demande,
                                   observation=observation, cree_par=user)
    numeroter(bon, "BS")
    for l in lignes:
        LigneBonSortie.objects.create(bon=bon, article=l["article"], quantite=l["quantite"])
    return bon


@transaction.atomic
def valider_bon_sortie(bon, user):
    if bon.statut != "BROUILLON":
        raise ValidationError({"detail": "Seul un brouillon peut être validé."})
    exiger_gestionnaire(user, bon.magasin)
    total = D0
    rebut = bon.motif == "REBUT"
    for l in bon.lignes.select_related("article", "article__categorie"):
        valeur, _ = sortir(bon.magasin, l.article, l.quantite, bon.date_sortie, ("BON_SORTIE", bon.pk, bon.numero), user, "REBUT" if rebut else "SORTIE",
                           None if rebut else bon.direction, avec_perimes=rebut)
        l.valeur = valeur
        l.save(update_fields=["valeur"])
        total += valeur
    bon.statut, bon.valide_par, bon.valide_le, bon.valeur_totale = "VALIDE", user, timezone.now(), total
    bon.save()
    return bon


@transaction.atomic
def rebuter_perimes(magasin, user, jour=None):
    """Crée et valide un bon de sortie « rebut » pour tous les lots périmés du magasin."""
    exiger_gestionnaire(user, magasin)
    jour = _jour(jour)
    par_article = {}
    for l in LotStock.objects.filter(magasin=magasin, quantite__gt=0, date_peremption__lt=jour).select_related("article"):
        par_article.setdefault(l.article, []).append(l)
    if not par_article:
        raise ValidationError({"detail": "Aucun lot périmé dans ce magasin."})
    bon = BonSortie.objects.create(magasin=magasin, date_sortie=jour, motif="REBUT", observation="Mise au rebut des lots périmés", cree_par=user)
    numeroter(bon, "BS")
    total = D0
    for article, lots in par_article.items():
        for l in lots:
            valeur, _ = sortir(magasin, article, l.quantite, jour, ("BON_SORTIE", bon.pk, bon.numero), user, "REBUT", None, True, l)
            LigneBonSortie.objects.create(bon=bon, article=article, quantite=l.quantite + 0, valeur=valeur)
            total += valeur
    bon.statut, bon.valide_par, bon.valide_le, bon.valeur_totale = "VALIDE", user, timezone.now(), total
    bon.save()
    return bon


# ---------------------------------------------------------------- Transferts
@transaction.atomic
def creer_transfert(user, source, destination, lignes, date_transfert=None, observation=""):
    exiger_gestionnaire(user, source)
    if source.pk == destination.pk:
        raise ValidationError({"detail": "Les magasins source et destination doivent être différents."})
    if not lignes:
        raise ValidationError({"detail": "Ajoutez au moins une ligne."})
    t = BonTransfert.objects.create(magasin_source=source, magasin_destination=destination, date_transfert=_jour(date_transfert), observation=observation, cree_par=user)
    numeroter(t, "BT")
    for l in lignes:
        LigneBonTransfert.objects.create(bon=t, article=l["article"], quantite=l["quantite"])
    return t


@transaction.atomic
def expedier_transfert(t, user):
    if t.statut != "BROUILLON":
        raise ValidationError({"detail": "Seul un brouillon peut être expédié."})
    exiger_gestionnaire(user, t.magasin_source)
    for l in t.lignes.select_related("article", "article__categorie"):
        valeur, sorties = sortir(t.magasin_source, l.article, l.quantite, t.date_transfert, ("BON_TRANSFERT", t.pk, t.numero), user, "TRANSFERT_SORTIE")
        l.valeur = valeur
        l.details_lots = [{"numero_lot": lot.numero_lot if lot else "", "date_peremption": str(lot.date_peremption) if lot and lot.date_peremption else None, "quantite": str(qte),
                           "cout_unitaire": str(cout), "valeur": str(val)} for lot, qte, cout, val in sorties]
        l.save()
    t.statut, t.expedie_par = "EXPEDIE", user
    t.save()
    return t


@transaction.atomic
def recevoir_transfert(t, user):
    if t.statut != "EXPEDIE":
        raise ValidationError({"detail": "Seul un transfert expédié peut être reçu."})
    exiger_gestionnaire(user, t.magasin_destination)
    for l in t.lignes.select_related("article", "article__categorie"):
        parts = l.details_lots or [{"numero_lot": "", "date_peremption": None, "quantite": str(l.quantite), "cout_unitaire": str(l.valeur / l.quantite), "valeur": str(l.valeur)}]
        for p in parts:
            dp = date.fromisoformat(p["date_peremption"]) if p.get("date_peremption") else None
            entrer(t.magasin_destination, l.article, p["quantite"], p["cout_unitaire"], t.date_transfert, ("BON_TRANSFERT", t.pk, t.numero), user, p.get("numero_lot", ""), dp, "TRANSFERT_ENTREE")
    t.statut, t.recu_par = "RECU", user
    t.save()
    return t


# ---------------------------------------------------------------- Demandes d'approvisionnement
@transaction.atomic
def creer_demande(user, magasin, lignes, objet, type_demande="INTERNE", direction=None, service=None, urgence=False, date_souhaitee=None):
    p = getattr(user, "profile", None)
    direction = direction or (p.direction if p else None)
    if direction is None:
        raise ValidationError({"direction": "Votre compte n'est rattaché à aucune direction."})
    if p and p.direction_id != direction.pk and not est_membre_finance(user):
        raise ValidationError({"direction": "Vous ne pouvez demander que pour votre propre direction."})
    if not (objet or "").strip() or not lignes:
        raise ValidationError({"detail": "Objet et au moins une ligne sont obligatoires."})
    d = DemandeAppro.objects.create(type_demande=type_demande, magasin=magasin, direction=direction, service=service, objet=objet, urgence=urgence, date_souhaitee=date_souhaitee, demandeur=user)
    numeroter(d, "DA")
    for l in lignes:
        if Decimal(str(l["quantite"])) <= 0:
            raise ValidationError({"detail": "Les quantités doivent être strictement positives."})
        LigneDemandeAppro.objects.create(demande=d, article=l["article"], quantite=l["quantite"])
    return d


def soumettre_demande(d, user):
    if d.statut != "BROUILLON":
        raise ValidationError({"detail": "Seul un brouillon peut être soumis."})
    if d.demandeur_id != user.pk:
        raise ValidationError({"detail": "Seul le demandeur soumet sa demande."})
    d.statut = "SOUMISE"
    d.save(update_fields=["statut"])
    return d


@transaction.atomic
def decider_demande(d, user, decision, accordees=None, motif=""):
    if d.statut != "SOUMISE":
        raise ValidationError({"detail": "Cette demande n'est pas en attente de décision."})
    exiger_gestionnaire(user, d.magasin)
    if d.demandeur_id == user.pk:
        raise ValidationError({"detail": "Vous ne pouvez pas valider votre propre demande."})
    if decision == "REJETEE":
        if not (motif or "").strip():
            raise ValidationError({"motif": "Motivez le rejet."})
        d.statut = "REJETEE"
    elif decision == "VALIDEE":
        accordees = accordees or {}
        for l in d.lignes.all():
            qte = Decimal(str(accordees.get(str(l.pk), accordees.get(l.pk, l.quantite))))
            if qte < 0 or qte > l.quantite:
                raise ValidationError({"detail": "Quantité accordée invalide (entre 0 et la quantité demandée)."})
            l.quantite_accordee = qte
            l.save(update_fields=["quantite_accordee"])
        if not d.lignes.filter(quantite_accordee__gt=0).exists():
            raise ValidationError({"detail": "Aucune quantité accordée : rejetez la demande."})
        d.statut = "VALIDEE"
    else:
        raise ValidationError({"decision": "Décision invalide."})
    d.decide_par, d.decide_le, d.motif_decision = user, timezone.now(), motif
    d.save()
    return d


@transaction.atomic
def servir_demande(d, user):
    """Crée et valide le bon de sortie correspondant aux quantités accordées."""
    if d.statut != "VALIDEE" or d.type_demande != "INTERNE":
        raise ValidationError({"detail": "Seule une demande interne validée peut être servie."})
    exiger_gestionnaire(user, d.magasin)
    lignes = [{"article": l.article, "quantite": l.quantite_accordee} for l in d.lignes.select_related("article") if l.quantite_accordee]
    bon = creer_bon_sortie(user, d.magasin, lignes, motif="CONSOMMATION", direction=d.direction, service=d.service, beneficiaire=d.demandeur.get_full_name() or d.demandeur.username,
                           demande=d, observation=f"Demande {d.numero}")
    valider_bon_sortie(bon, user)
    d.statut = "SERVIE"
    d.save(update_fields=["statut"])
    return bon


@transaction.atomic
def transformer_en_depense(d, user):
    """Transforme une demande de réapprovisionnement validée en dossier de dépense (achat) à l'état de brouillon."""
    from expenses import services as dep

    if d.statut != "VALIDEE" or d.type_demande != "ACHAT":
        raise ValidationError({"detail": "Seule une demande de réapprovisionnement validée peut devenir une dépense."})
    exiger_gestionnaire(user, d.magasin)
    montant = sum((l.quantite_accordee * l.article.prix_reference for l in d.lignes.select_related("article") if l.quantite_accordee), D0)
    if montant <= 0:
        raise ValidationError({"detail": "Les articles n'ont pas de prix de référence : renseignez-les pour estimer le montant."})
    detail = "; ".join(f"{l.article.designation} x {l.quantite_accordee}" for l in d.lignes.select_related("article") if l.quantite_accordee)
    dossier = dep.creer_dossier(d.demandeur, type_depense="ACHAT", objet=d.objet[:255], montant_estime=q2(montant), direction=d.direction, description=f"Demande {d.numero} : {detail}"[:2000])
    d.dossier_depense, d.statut = dossier, "TRANSFORMEE"
    d.save(update_fields=["dossier_depense", "statut"])
    return dossier


# ---------------------------------------------------------------- Inventaires
@transaction.atomic
def ouvrir_inventaire(user, magasin, libelle, date_inventaire=None):
    exiger_gestionnaire(user, magasin)
    if not (libelle or "").strip():
        raise ValidationError({"libelle": "Libellé obligatoire."})
    if magasin.inventaires.filter(statut="OUVERT").exists():
        raise ValidationError({"detail": "Un inventaire est déjà en cours dans ce magasin."})
    inv = InventaireMagasin.objects.create(magasin=magasin, libelle=libelle, date_inventaire=_jour(date_inventaire), cree_par=user)
    numeroter(inv, "INV")
    for n in NiveauStock.objects.filter(magasin=magasin, quantite__gt=0).select_related("article", "article__categorie"):
        if n.article.gere_par_lots:
            for l in LotStock.objects.filter(magasin=magasin, article=n.article, quantite__gt=0):
                LigneInventaireMagasin.objects.create(inventaire=inv, article=n.article, lot=l, quantite_theorique=l.quantite, cout_unitaire=n.cout_moyen)
        else:
            LigneInventaireMagasin.objects.create(inventaire=inv, article=n.article, quantite_theorique=n.quantite, cout_unitaire=n.cout_moyen)
    if not inv.lignes.exists():
        raise ValidationError({"detail": "Ce magasin est vide : rien à inventorier."})
    return inv


def compter(ligne, user, quantite, commentaire=""):
    inv = ligne.inventaire
    if inv.statut != "OUVERT":
        raise ValidationError({"detail": "Cet inventaire n'est plus en cours."})
    exiger_gestionnaire(user, inv.magasin)
    quantite = qq(quantite)
    if quantite < 0:
        raise ValidationError({"quantite": "Quantité invalide."})
    ligne.quantite_comptee, ligne.commentaire = quantite, commentaire[:255]
    ligne.save()
    return ligne


def resume_inventaire(inv):
    lignes = list(inv.lignes.all())
    comptees = [l for l in lignes if l.quantite_comptee is not None]
    ecarts = [l for l in comptees if l.ecart != 0]
    return {"total": len(lignes), "comptees": len(comptees), "avancement": round(len(comptees) * 100 / len(lignes), 1) if lignes else 0.0, "ecarts": len(ecarts),
            "valeur_ecart": q2(sum((l.ecart * l.cout_unitaire for l in ecarts), D0)), "valeur_theorique": q2(sum((l.quantite_theorique * l.cout_unitaire for l in lignes), D0))}


@transaction.atomic
def cloturer_inventaire_stock(inv, user, forcer=False):
    if inv.statut != "OUVERT":
        raise ValidationError({"detail": "Cet inventaire n'est plus en cours."})
    exiger_gestionnaire(user, inv.magasin)
    r = resume_inventaire(inv)
    if r["comptees"] < r["total"] and not forcer:
        raise ValidationError({"detail": f"{r['total'] - r['comptees']} ligne(s) non comptée(s) : comptez-les ou confirmez la clôture (considérées conformes)."})
    inv.lignes.filter(quantite_comptee__isnull=True).update(quantite_comptee=F("quantite_theorique"), commentaire="Non comptée : considérée conforme")
    inv.statut = "CLOS"
    inv.save(update_fields=["statut"])
    return inv


@transaction.atomic
def ajuster_inventaire(inv, user):
    """Applique les écarts : ajustements positifs au coût moyen, négatifs au coût moyen. Un autre gestionnaire que celui qui a ouvert l'inventaire, ou l'encadrement."""
    if inv.statut != "CLOS":
        raise ValidationError({"detail": "Clôturez l'inventaire avant d'ajuster le stock."})
    exiger_gestionnaire(user, inv.magasin)
    if inv.cree_par_id == user.pk and not est_encadrement_finance(user):
        raise ValidationError({"detail": "L'ajustement est validé par un autre gestionnaire (ou l'encadrement du pôle financier)."})
    n_ajust = 0
    for l in inv.lignes.select_related("article", "article__categorie", "lot"):
        e = l.ecart
        if not e:
            continue
        doc = ("INVENTAIRE", inv.pk, inv.numero)
        if e > 0:
            n = niveau(inv.magasin, l.article)
            cout = n.cout_moyen or l.cout_unitaire or l.article.prix_reference
            lot = l.lot
            if lot is not None:
                entrer(inv.magasin, l.article, e, cout, inv.date_inventaire, doc, user, lot.numero_lot, lot.date_peremption, "AJUSTEMENT_PLUS")
            else:
                entrer(inv.magasin, l.article, e, cout, inv.date_inventaire, doc, user, "", None, "AJUSTEMENT_PLUS")
        else:
            sortir(inv.magasin, l.article, -e, inv.date_inventaire, doc, user, "AJUSTEMENT_MOINS", None, True, l.lot)
        n_ajust += 1
    inv.statut, inv.ajuste_par = "AJUSTE", user
    inv.save()
    return inv, n_ajust


@transaction.atomic
def quarantaine(lot, user, mettre, motif=""):
    exiger_gestionnaire(user, lot.magasin)
    if mettre and not (motif or "").strip():
        raise ValidationError({"motif": "Indiquez le motif de la quarantaine."})
    if lot.quantite <= 0:
        raise ValidationError({"detail": "Lot épuisé."})
    lot.statut, lot.motif_quarantaine = ("QUARANTAINE", motif) if mettre else ("ACTIF", "")
    lot.save(update_fields=["statut", "motif_quarantaine"])
    return lot


# ---------------------------------------------------------------- Alertes
def totaux_articles():
    return {r["article"]: (r["q"] or D0, r["v"] or D0) for r in NiveauStock.objects.values("article").annotate(q=Sum("quantite"), v=Sum("valeur"))}


def alertes(magasin_ids=None):
    today = timezone.localdate()
    defaut = int(get_parametre("stock_alerte_peremption_jours", 60) or 60)
    out = []

    def add(niveau_, titre, detail, lien="articles"):
        out.append({"niveau": niveau_, "titre": titre, "detail": detail, "lien": lien})

    totaux = totaux_articles() if magasin_ids is None else {
        r["article"]: (r["q"] or D0, r["v"] or D0) for r in NiveauStock.objects.filter(magasin_id__in=magasin_ids).values("article").annotate(q=Sum("quantite"), v=Sum("valeur"))}
    for a in ArticleStock.objects.filter(actif=True).select_related("categorie"):
        qte = totaux.get(a.pk, (D0, D0))[0]
        if a.stock_minimum > 0 or a.seuil_reappro > 0:
            if qte <= 0:
                add("critique", f"Rupture : {a.designation}", f"Stock nul (seuil de réapprovisionnement {a.seuil_reappro} {a.unite}).")
            elif a.stock_minimum > 0 and qte <= a.stock_minimum:
                add("critique", f"Sous le stock de sécurité : {a.designation}", f"{qte} {a.unite} pour un minimum de {a.stock_minimum}.")
            elif a.seuil_reappro > 0 and qte <= a.seuil_reappro:
                suggestion = f" Quantité habituelle à commander : {a.quantite_reappro} {a.unite}." if a.quantite_reappro else ""
                add("avertissement", f"À réapprovisionner : {a.designation}", f"{qte} {a.unite} pour un seuil de {a.seuil_reappro}.{suggestion}")
    lots = LotStock.objects.filter(quantite__gt=0, date_peremption__isnull=False).select_related("article", "magasin")
    if magasin_ids is not None:
        lots = lots.filter(magasin_id__in=magasin_ids)
    for l in lots:
        horizon = today + timedelta(days=l.article.delai_alerte_peremption or defaut)
        if l.date_peremption < today:
            add("critique", f"Lot périmé : {l.article.designation} ({l.numero_lot})", f"{l.quantite} {l.article.unite} périmé(s) depuis le {l.date_peremption:%d/%m/%Y} - {l.magasin.nom}", "lots")
        elif l.date_peremption <= horizon:
            add("avertissement", f"Péremption proche : {l.article.designation} ({l.numero_lot})", f"{l.quantite} {l.article.unite} - {l.date_peremption:%d/%m/%Y} - {l.magasin.nom}", "lots")
    for l in lots.filter(statut="QUARANTAINE"):
        add("avertissement", f"Lot en quarantaine : {l.article.designation} ({l.numero_lot})", l.motif_quarantaine, "lots")
    ordre = {"critique": 0, "avertissement": 1}
    return sorted(out, key=lambda a: ordre[a["niveau"]])


# ---------------------------------------------------------------- États
def _signe(champ):
    return Case(When(sens=1, then=F(champ)), default=-F(champ), output_field=DecimalField(max_digits=18, decimal_places=3))


def etat_stock(au=None, magasin=None, categorie=None):
    """Quantités et valeur par article. Sans date : situation courante ; avec date : reconstituée à partir du journal des mouvements."""
    if au is None or au >= timezone.localdate():
        qs = NiveauStock.objects.filter(quantite__gt=0)
        if magasin:
            qs = qs.filter(magasin=magasin)
        if categorie:
            qs = qs.filter(article__categorie=categorie)
        agg = qs.values("article", "article__reference", "article__designation", "article__unite", "article__categorie__libelle", "article__categorie__compte_stock__numero").annotate(
            qte=Sum("quantite"), val=Sum("valeur"))
        rows = [{"article": r["article"], "reference": r["article__reference"], "designation": r["article__designation"], "unite": r["article__unite"], "categorie": r["article__categorie__libelle"],
                 "compte": r["article__categorie__compte_stock__numero"], "quantite": r["qte"], "valeur": r["val"]} for r in agg]
    else:
        qs = MouvementStock.objects.filter(date_mouvement__lte=au)
        if magasin:
            qs = qs.filter(magasin=magasin)
        if categorie:
            qs = qs.filter(article__categorie=categorie)
        agg = qs.values("article", "article__reference", "article__designation", "article__unite", "article__categorie__libelle", "article__categorie__compte_stock__numero").annotate(
            qte=Sum(Case(When(sens=1, then=F("quantite")), default=-F("quantite"), output_field=DecimalField(max_digits=18, decimal_places=3))),
            val=Sum(Case(When(sens=1, then=F("valeur")), default=-F("valeur"), output_field=DecimalField(max_digits=18, decimal_places=2))))
        rows = [{"article": r["article"], "reference": r["article__reference"], "designation": r["article__designation"], "unite": r["article__unite"], "categorie": r["article__categorie__libelle"],
                 "compte": r["article__categorie__compte_stock__numero"], "quantite": r["qte"], "valeur": r["val"]} for r in agg if r["qte"] and r["qte"] > 0]
    for r in rows:
        r["cout_moyen"] = q2(r["valeur"] / r["quantite"]) if r["quantite"] else D0
    rows.sort(key=lambda r: (r["categorie"], r["designation"]))
    return rows


def valorisation_comptable(au=None):
    """Valeur du stock par compte de stock (classe 3) : base d'information pour l'Agent comptable (aucune écriture n'est générée)."""
    par = {}
    for r in etat_stock(au):
        k = r["compte"] or "—"
        par[k] = par.get(k, D0) + r["valeur"]
    return [{"compte": k, "valeur": v} for k, v in sorted(par.items())]


def consommations(debut=None, fin=None, direction=None):
    fin = fin or timezone.localdate()
    debut = debut or (fin - timedelta(days=365))
    qs = MouvementStock.objects.filter(type_mouvement="SORTIE", date_mouvement__range=(debut, fin)).select_related("direction", "article__categorie")
    if direction:
        qs = qs.filter(direction=direction)
    par_dir, par_cat, mensuel, detail = {}, {}, {}, {}
    for m in qs:
        nom = m.direction.nom if m.direction else "Non affecté"
        d = par_dir.setdefault(nom, {"direction": nom, "valeur": D0, "lignes": 0})
        d["valeur"] += m.valeur
        d["lignes"] += 1
        c = par_cat.setdefault(m.article.categorie.libelle, {"categorie": m.article.categorie.libelle, "valeur": D0})
        c["valeur"] += m.valeur
        mois = f"{m.date_mouvement:%Y-%m}"
        mensuel.setdefault(mois, {"mois": mois, "valeur": D0})["valeur"] += m.valeur
        k = (nom, m.article_id)
        x = detail.setdefault(k, {"direction": nom, "article": m.article.designation, "unite": m.article.unite, "quantite": D0, "valeur": D0})
        x["quantite"] += m.quantite
        x["valeur"] += m.valeur
    return {"debut": debut, "fin": fin, "total": sum((d["valeur"] for d in par_dir.values()), D0), "par_direction": sorted(par_dir.values(), key=lambda r: -r["valeur"]),
            "par_categorie": sorted(par_cat.values(), key=lambda r: -r["valeur"]), "mensuel": [mensuel[k] for k in sorted(mensuel)],
            "detail": sorted(detail.values(), key=lambda r: (r["direction"], -r["valeur"]))}


def dashboard(user):
    today = timezone.localdate()
    ids = None if est_membre_finance(user) else magasins_geres(user)
    nv = NiveauStock.objects.filter(quantite__gt=0)
    if ids is not None:
        nv = nv.filter(magasin_id__in=ids)
    tot = nv.aggregate(v=Sum("valeur"), n=Count("article", distinct=True))
    al = alertes(ids)
    docs = {
        "entrees_brouillon": BonEntree.objects.filter(statut="BROUILLON").count(), "sorties_brouillon": BonSortie.objects.filter(statut="BROUILLON").count(),
        "transferts_en_cours": BonTransfert.objects.filter(statut__in=("BROUILLON", "EXPEDIE")).count(), "demandes_a_traiter": DemandeAppro.objects.filter(statut__in=("SOUMISE", "VALIDEE")).count(),
        "inventaires_ouverts": InventaireMagasin.objects.filter(statut__in=("OUVERT", "CLOS")).count(),
    }
    if ids is not None:
        docs = {k: v for k, v in docs.items()}
    par_magasin = [{"id": m.pk, "nom": m.nom, "valeur": nv.filter(magasin=m).aggregate(v=Sum("valeur"))["v"] or D0, "articles": nv.filter(magasin=m).count()}
                   for m in Magasin.objects.filter(actif=True) if ids is None or m.pk in ids]
    conso = consommations(today - timedelta(days=30), today)
    return {"valeur": tot["v"] or D0, "articles": tot["n"] or 0, "ruptures": sum(1 for a in al if a["titre"].startswith("Rupture")), "a_reapprovisionner": sum(1 for a in al if "approvisionner" in a["titre"]),
            "perimes": sum(1 for a in al if a["titre"].startswith("Lot périmé")), "peremption_proche": sum(1 for a in al if a["titre"].startswith("Péremption")), "alertes": al, "documents": docs,
            "par_magasin": par_magasin, "consommation_30j": {"total": conso["total"], "par_direction": conso["par_direction"][:5]}}


# ---------------------------------------------------------------- Reprise des stocks existants
@transaction.atomic
def importer_stock_existant(user):
    """Reprend les articles du stock laboratoire (`stock`) et du stock administratif (`daaf_stock`) sans les modifier. Idempotent ; le stock initial entre par un bon de reprise validé."""
    from daaf_stock.models import ArticleStock as ArticleAdmin
    from stock.models import Article as ArticleLabo

    rapport = {"labo": 0, "admin": 0, "bons": 0}
    magasins_bons = {}

    def bon_reprise(magasin):
        if magasin.pk not in magasins_bons:
            b = BonEntree.objects.create(magasin=magasin, date_entree=timezone.localdate(), origine="REPRISE", observation="Reprise du stock existant", cree_par=user)
            numeroter(b, "BE")
            magasins_bons[magasin.pk] = b
        return magasins_bons[magasin.pk]

    labo_defaut, _ = Magasin.objects.get_or_create(code="MAG-LABO", defaults={"nom": "Magasin du laboratoire", "type_magasin": "LABO"})
    admin_defaut, _ = Magasin.objects.get_or_create(code="MAG-ADMIN", defaults={"nom": "Magasin administratif", "type_magasin": "ADMIN"})
    cat_admin, _ = CategorieStock.objects.get_or_create(code="ADMIN", defaults={"libelle": "Articles administratifs", "famille": "ADMIN"})

    for a in ArticleLabo.objects.filter(article_financier__isnull=True).select_related("categorie", "emplacement__entrepot").prefetch_related("lots"):
        src = a.categorie
        cat, _ = CategorieStock.objects.get_or_create(code=(f"L-{src.code}" if src else "LABO")[:20], defaults={
            "libelle": src.nom if src else "Consommables de laboratoire", "famille": "REACTIF" if src and "réactif" in src.nom.lower() else "CONSOMMABLE",
            "gere_par_lots": a.lots.exists(), "peremption_obligatoire": False})
        if a.lots.exists() and not cat.gere_par_lots:
            cat.gere_par_lots = True
            cat.save(update_fields=["gere_par_lots"])
        ent = a.emplacement.entrepot if a.emplacement_id else None
        magasin = labo_defaut
        if ent is not None:
            magasin, _ = Magasin.objects.get_or_create(source_entrepot=ent, defaults={"code": f"MAG-{ent.code}"[:20], "nom": ent.nom, "type_magasin": "LABO"})
        art = creer_article(designation=a.designation, categorie=cat, unite=a.unite_mesure, prix_reference=a.prix_unitaire, seuil_reappro=qq(a.seuil_alerte), source_stock_labo=a)
        bon = bon_reprise(magasin)
        restant = qq(a.quantite_stock)
        for l in a.lots.filter(quantite_restante__gt=0):
            LigneBonEntree.objects.create(bon=bon, article=art, quantite=qq(l.quantite_restante), cout_unitaire=a.prix_unitaire, numero_lot=l.numero_lot, date_peremption=l.date_peremption)
            restant -= qq(l.quantite_restante)
        if restant > 0:
            LigneBonEntree.objects.create(bon=bon, article=art, quantite=restant, cout_unitaire=a.prix_unitaire, numero_lot="REPRISE" if cat.gere_par_lots else "")
        rapport["labo"] += 1
    for a in ArticleAdmin.objects.filter(article_financier__isnull=True).prefetch_related("lots"):
        art = creer_article(designation=a.designation, categorie=cat_admin, unite=a.unite, prix_reference=a.prix_unitaire, seuil_reappro=qq(a.seuil_alerte), source_stock_admin=a)
        if a.quantite_stock > 0:
            LigneBonEntree.objects.create(bon=bon_reprise(admin_defaut), article=art, quantite=qq(a.quantite_stock), cout_unitaire=a.prix_unitaire)
        rapport["admin"] += 1
    for b in magasins_bons.values():
        if not b.lignes.exists():
            b.delete()
            continue
        valider_bon_entree_reprise(b, user)
        rapport["bons"] += 1
    return rapport


def valider_bon_entree_reprise(bon, user):
    """Validation d'un bon de reprise (hors contrôle de séparation des tâches : opération administrative unique)."""
    for l in bon.lignes.select_related("article", "article__categorie"):
        entrer(bon.magasin, l.article, l.quantite, l.cout_unitaire, bon.date_entree, ("BON_ENTREE", bon.pk, bon.numero), user, l.numero_lot, l.date_peremption)
    bon.statut, bon.valide_par, bon.valide_le = "VALIDE", user, timezone.now()
    bon.save()


# ---------------------------------------------------------------- Mise en place
CATEGORIES_DEFAUT = [
    ("FOURN", "Fournitures de bureau", "FOURNITURE", False, False, False, "31"),
    ("CONSO", "Consommables de laboratoire", "CONSOMMABLE", False, False, False, "32"),
    ("REACT", "Réactifs", "REACTIF", True, True, False, "32"),
    ("CHIM", "Produits chimiques", "PRODUIT_CHIMIQUE", True, True, True, "32"),
    ("ADMIN", "Articles administratifs", "ADMIN", False, False, False, "31"),
]


def seed_stock():
    from comptabilite_ecritures.models import CompteComptable

    n = 0
    for code, lib, fam, lots, per, dang, compte in CATEGORIES_DEFAUT:
        _, cree = CategorieStock.objects.get_or_create(code=code, defaults={"libelle": lib, "famille": fam, "gere_par_lots": lots, "peremption_obligatoire": per, "dangereux": dang,
                                                                           "compte_stock": CompteComptable.objects.filter(numero=compte).first()})
        n += cree
    for code, nom, typ in (("MAG-CENTRAL", "Magasin central", "ADMIN"), ("MAG-LABO", "Magasin du laboratoire", "LABO")):
        _, cree = Magasin.objects.get_or_create(code=code, defaults={"nom": nom, "type_magasin": typ})
        n += cree
    return n
