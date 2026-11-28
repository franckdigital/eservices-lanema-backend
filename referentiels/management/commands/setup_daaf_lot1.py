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
]

CIRCUITS = [
    ("DEPENSE", "Validation d'une dépense", "Tous montants validés par la DAAF ; délégable au responsable financier."),
    ("VIREMENT_CREDIT", "Validation d'un virement de crédits", "Tous montants validés par la DAAF ; délégable au responsable financier."),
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

        for code, lib, desc in CIRCUITS:
            c, cree = CircuitValidation.objects.get_or_create(code=code, defaults={"libelle": lib, "description": desc})
            if cree:
                EtapeCircuit.objects.create(circuit=c, ordre=1, libelle="Validation DAAF", approbateur="DAAF", delegable=True)
                self.stdout.write(f"  Circuit {code} créé")

        if not opts["sans_tiers"]:
            bilan = synchroniser_tiers()
            self.stdout.write(f"  Tiers : {bilan['crees']} créé(s), {bilan['mis_a_jour']} mis à jour")
        self.stdout.write(self.style.SUCCESS("Lot 1 en place."))
