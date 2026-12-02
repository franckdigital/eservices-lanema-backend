"""Mise en place idempotente du Lot 1 du système financier intégré.

Crée (sans doublon, sans rien supprimer) :
- la structure DAAF / Service financier / Agence comptable ;
- les devises (XOF base, EUR, USD), les paramètres généraux, l'exercice courant ;
- le plan comptable SYSCOHADA (base) et les journaux ;
- les circuits de validation par défaut ;
- la synchronisation du référentiel Tiers avec les anciennes tables.

Aucune donnée de démonstration. Sans risque en production.

Usage :
    python manage.py setup_daaf_lot1 [--sans-tiers]
"""
from datetime import date

from django.core.management.base import BaseCommand
from django.db import transaction

from comptabilite_ecritures.models import CompteComptable, JournalComptable
from core.models import Direction
from referentiels import syscohada
from referentiels.models import Devise, ExerciceBudgetaire, Parametre
from referentiels.sync import synchroniser_tiers
from workflow.models import CircuitValidation, EtapeCircuit

NOM_DAAF = "Direction Administrative et Financière - DAAF"
NOM_SF = "DAAF — Service financier"
NOM_AC = "Agence comptable"

PARAMETRES = [
    ("organisme_nom", "LANEMA", "TEXT", "general", "Nom de l'organisme"),
    ("devise_base", "XOF", "TEXT", "general", "Devise de base de la comptabilité"),
    ("exercice_obligatoire", "false", "BOOL", "budget", "Refuser toute écriture hors exercice défini"),
    ("plan_comptable", "SYSCOHADA révisé", "TEXT", "comptabilite", "Référentiel comptable applicable"),
    ("tva_taux_defaut", "18", "DECIMAL", "recettes", "Taux de TVA par défaut (%) des devis et titres de recettes - à confirmer avec la DAAF"),
    ("pilotage_seuil_tendance_pct", "25", "DECIMAL", "pilotage", "Variation (%) sur trois mois au-delà de laquelle une tendance des recettes ou des dépenses est signalée"),
    ("paie_plafond_avance_pct", "0", "DECIMAL", "personnel", "Plafond d'une avance sur salaire (% du salaire de base). 0 = non contrôlé - à confirmer avec la DAAF"),
    ("paie_taux_charges_patronales", "0", "DECIMAL", "personnel", "Taux de charges patronales (%) utilisé par la simulation quand la paie importée n'en contient pas - à renseigner avec le service RH"),
    ("stock_alerte_peremption_jours", "60", "INT", "stocks", "Délai d'alerte avant péremption d'un lot (jours), modifiable par article - à confirmer avec le responsable des stocks"),
    ("patrimoine_seuil_capitalisation", "0", "DECIMAL", "patrimoine", "Valeur minimale d'un bien pour être immobilisé (FCFA). 0 = non défini - à confirmer avec l'Agent comptable"),
    ("patrimoine_alerte_jours", "30", "INT", "patrimoine", "Délai d'alerte avant échéance des garanties et maintenances (jours)"),
    ("patrimoine_inventaire_mois", "12", "INT", "patrimoine", "Périodicité attendue de l'inventaire physique (mois)"),
    ("marche_seuil_cotation", "0", "DECIMAL", "marches", "Montant jusqu'auquel la demande de cotation est indicative (FCFA). 0 = non défini - à confirmer avec la DAAF selon le code des marchés applicable"),
    ("marche_seuil_consultation", "0", "DECIMAL", "marches", "Montant jusqu'auquel la consultation restreinte est indicative (FCFA). 0 = non défini - à confirmer avec la DAAF"),
    ("marche_offres_minimum", "1", "INT", "marches", "Nombre minimum d'offres pour ouvrir les plis (à confirmer avec la DAAF)"),
    ("marche_ponderation_technique", "70", "DECIMAL", "marches", "Poids de la note technique (%) dans la note globale ; le complément va à la note financière - à confirmer"),
    ("marche_plafond_avenants_pct", "0", "DECIMAL", "marches", "Plafond cumulé des avenants (% du montant initial). 0 = non contrôlé - à confirmer avec la DAAF"),
    ("marche_alerte_jours", "30", "INT", "marches", "Délai d'alerte avant échéance des garanties et documents des fournisseurs (jours)"),
    ("delai_paiement_jours", "30", "INT", "recettes", "Délai de paiement par défaut des titres de recettes (jours)"),
    ("relance_delais_jours", "7,21,45", "TEXT", "recettes", "Jours de retard déclenchant les relances de niveau 1, 2 et 3"),
    ("seuil_tresorerie_minimum", "0", "DECIMAL", "tresorerie", "Trésorerie minimale souhaitée (FCFA) : en dessous, une alerte est émise - à fixer par la DAAF"),
    ("tresorerie_horizon_jours", "90", "INT", "tresorerie", "Horizon des prévisions de trésorerie (jours)"),
    ("delai_decaissement_jours", "15", "INT", "tresorerie", "Délai estimé entre l'ordonnancement et le paiement effectif (jours)"),
    ("delai_recouvrement_retard_jours", "30", "INT", "tresorerie", "Délai estimé d'encaissement d'un titre déjà échu (jours)"),
    ("prevision_engagements_jours", "45", "INT", "tresorerie", "Délai estimé de paiement des dépenses engagées non encore ordonnancées (jours)"),
    ("titres_auto_factures", "false", "BOOL", "recettes", "Créer automatiquement un titre de recette pour les factures du laboratoire réglées ou engagées"),
]

# (code, libellé, description, étapes[(libellé, approbateur, délégable)])
CIRCUITS = [
    ("DEPENSE", "Validation d'une dépense", "Tous montants validés par la DAAF ; délégable au responsable financier.",
     [("Validation DAAF", "DAAF", True)]),
    ("VIREMENT_CREDIT", "Validation d'un virement de crédits", "Tous montants validés par la DAAF ; délégable au responsable financier.",
     [("Validation DAAF", "DAAF", True)]),
    ("DEPENSE_BESOIN", "Validation d'un besoin de dépense", "Validation du responsable de service, puis contrôle budgétaire et validation de la DAAF.",
     [("Validation du responsable de service", "SUPERIEUR", False), ("Contrôle budgétaire et validation DAAF", "DAAF", True)]),
    ("ORDONNANCEMENT", "Validation d'un ordonnancement", "L'ordonnancement d'une dépense liquidée est validé par la DAAF (délégable au responsable financier).",
     [("Validation de l'ordonnancement par la DAAF", "DAAF", True)]),
    ("DEVIS_ACTIVITE", "Validation d'un devis (hors laboratoire)", "Validé par la DAAF (délégable au responsable financier). Des tranches de montant peuvent être configurées.",
     [("Validation DAAF", "DAAF", True)]),
    ("TITRE_RECETTE", "Validation d'un titre de recette manuel", "Un titre saisi sans devis est validé par la DAAF (délégable).", [("Validation DAAF", "DAAF", True)]),
    ("AVOIR", "Validation d'un avoir", "Un avoir est validé par la DAAF (délégable).", [("Validation DAAF", "DAAF", True)]),
    ("ATTRIBUTION_MARCHE", "Attribution d'un marché", "L'attribution d'un marché au soumissionnaire retenu est validée par la DAAF (délégable). Des tranches de montant (validation DG) peuvent être configurées.",
     [("Validation de l'attribution par la DAAF", "DAAF", True)]),
    ("SORTIE_PATRIMOINE", "Sortie du patrimoine", "La réforme, la cession, le don ou la perte d'un bien est validée par la DAAF (délégable).", [("Validation de la sortie par la DAAF", "DAAF", True)]),
    ("AVANCE_PERSONNEL", "Avance sur salaire", "Une avance au personnel est autorisée par la DAAF (délégable).", [("Autorisation de l'avance par la DAAF", "DAAF", True)]),
    ("BUDGET", "Validation du budget", "Arbitrage et validation par la DAAF, puis validation par le Directeur général.",
     [("Arbitrage et validation DAAF", "DAAF", True), ("Validation Directeur général", "DG", False)]),
]


class Command(BaseCommand):
    help = "Met en place le Lot 1 (structure DAAF, référentiels, SYSCOHADA, circuits). Idempotent."

    def add_arguments(self, parser):
        parser.add_argument("--sans-tiers", action="store_true", help="Ne pas synchroniser les tiers")

    @transaction.atomic
    def handle(self, *args, **opts):
        daaf, c1 = Direction.objects.get_or_create(nom=NOM_DAAF, defaults={"type_direction": "direction", "description": "Direction Administrative et Financière"})
        sf, c2 = Direction.objects.get_or_create(
            nom=NOM_SF, defaults={"type_direction": "direction", "parent_direction": daaf, "description": "Service financier de la DAAF"})
        if not sf.parent_direction_id:
            sf.parent_direction = daaf
            sf.save()
        ac, c3 = Direction.objects.get_or_create(nom=NOM_AC, defaults={"type_direction": "direction", "description": "Agence comptable (Agent comptable)"})
        for nom, cree in ((NOM_DAAF, c1), (NOM_SF, c2), (NOM_AC, c3)):
            self.stdout.write(f"  Direction « {nom} » : {'créée' if cree else 'déjà présente'}")

        for code, lib, sym, dec, base in (("XOF", "Franc CFA (BCEAO)", "F CFA", 0, True), ("EUR", "Euro", "€", 2, False), ("USD", "Dollar américain", "$", 2, False)):
            Devise.objects.get_or_create(code=code, defaults={"libelle": lib, "symbole": sym, "decimales": dec, "est_devise_base": base})
        if not Devise.objects.filter(est_devise_base=True).exists():
            d = Devise.objects.get(code="XOF")
            d.est_devise_base = True
            d.save()

        for cle, val, typ, grp, desc in PARAMETRES:
            Parametre.objects.get_or_create(cle=cle, defaults={"valeur": val, "type_valeur": typ, "groupe": grp, "description": desc})

        an = date.today().year
        if not ExerciceBudgetaire.objects.exists():
            ExerciceBudgetaire.objects.create(code=str(an), libelle=f"Exercice {an}", date_debut=date(an, 1, 1), date_fin=date(an, 12, 31),
                                              statut="OUVERT", est_courant=True)
            self.stdout.write(f"  Exercice {an} créé (ouvert, courant)")

        nb = 0
        for numero, intitule, typ in syscohada.COMPTES:
            _, cree = CompteComptable.objects.get_or_create(numero=numero, defaults={"intitule": intitule, "type_compte": typ})
            nb += cree
        for code, lib in syscohada.JOURNAUX:
            JournalComptable.objects.get_or_create(code=code, defaults={"libelle": lib})
        self.stdout.write(f"  Plan SYSCOHADA : {nb} compte(s) ajouté(s) ({CompteComptable.objects.count()} au total)")

        from public_accounting import services as comptabilite

        n_param = comptabilite.seed_parametrage()
        for ex in ExerciceBudgetaire.objects.all():
            comptabilite.ensure_periodes(ex)
        self.stdout.write(f"  Comptabilité (Lot 6) : {n_param} paramétrage(s) de comptes ajouté(s), périodes comptables créées")

        from assets import services as patrimoine

        self.stdout.write(f"  Patrimoine (Lot 8) : {patrimoine.seed_categories()} catégorie(s) d'immobilisations ajoutée(s)")

        from inventory import services as stocks

        self.stdout.write(f"  Stocks (Lot 9) : {stocks.seed_stock()} catégorie(s) et magasin(s) ajouté(s)")

        from payroll import services as paie

        self.stdout.write(f"  Personnel (Lot 10) : {paie.seed_rubriques()} rubrique(s) de paie ajoutée(s)")

        from analytique import services as analytique

        self.stdout.write(f"  Analytique (Lot 11) : {analytique.seed_centres()} centre(s) de coûts créé(s) (un par direction)")

        from pilotage import services as pilotage

        self.stdout.write(f"  Pilotage (Lot 12) : {pilotage.seed_points()} point(s) de contrôle interne ajouté(s)")

        for code, lib, desc, etapes in CIRCUITS:
            c, cree = CircuitValidation.objects.get_or_create(code=code, defaults={"libelle": lib, "description": desc})
            if cree:
                for i, (lib_e, appr, deleg, *tranche) in enumerate(etapes, start=1):
                    mn, mx = (tranche + [0, None])[:2] if tranche else (0, None)
                    EtapeCircuit.objects.create(circuit=c, ordre=i, libelle=lib_e, approbateur=appr, delegable=deleg, montant_min=mn, montant_max=mx)
                self.stdout.write(f"  Circuit {code} créé")

        if not opts["sans_tiers"]:
            bilan = synchroniser_tiers()
            self.stdout.write(f"  Tiers : {bilan['crees']} créé(s), {bilan['mis_a_jour']} mis à jour")
        self.stdout.write(self.style.SUCCESS("Lot 1 en place."))
