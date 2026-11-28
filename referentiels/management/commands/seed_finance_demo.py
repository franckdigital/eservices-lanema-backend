"""Comptes et données de DÉMONSTRATION du pôle financier (DAAF, Service financier,
Agence comptable, DG, service demandeur) pour découvrir les écrans de chaque rôle.

⚠ DÉMONSTRATION UNIQUEMENT — ne pas lancer en production : les comptes ont un
mot de passe connu. Par sécurité, la commande refuse de s'exécuter quand
DEBUG=False, sauf avec --force.

Idempotent : relançable sans doublon. Lance d'abord `setup_daaf_lot1` (structure,
référentiels, SYSCOHADA, circuits).

Usage :
    python manage.py seed_finance_demo
    python manage.py seed_finance_demo --sans-donnees      # comptes seulement
    python manage.py seed_finance_demo --password 'MotDePasse!'
"""
from datetime import date, timedelta

from django.conf import settings
from django.contrib.auth.models import User
from django.core.management import call_command
from django.core.management.base import BaseCommand, CommandError

from core.models import Direction, UserProfile
from referentiels.models import Devise, TauxChange, Tiers
from workflow import engine
from workflow.models import CircuitValidation, Delegation

DEFAULT_PASSWORD = "Lanema2024!"
NOM_DAAF = "Direction Administrative et Financière - DAAF"
NOM_SF = "DAAF — Service financier"
NOM_AC = "Agence comptable"
NOM_TECH = "Direction des Essais et Analyses de Laboratoire"

# (username, prénom, nom, rôle e-diligence, direction, description affichée)
COMPTES = [
    ("daaf.demo", "Awa", "Koné", "DIRECTEUR", "DAAF", "DAAF : valide toutes les demandes, administre les référentiels, délègue"),
    ("resp.financier.demo", "Yao", "Kouassi", "CHEF_SERVICE", "SF", "Responsable financier : suppléant de la DAAF par délégation, gère les tiers"),
    ("agent.financier.demo", "Mariam", "Diabaté", "AGENT", "SF", "Agent du Service financier : consultation (lecture seule)"),
    ("agent.comptable.demo", "Ibrahim", "Sanogo", "DIRECTEUR", "AC", "Agent comptable : direction de l'Agence comptable"),
    ("agent.ac.demo", "Fatou", "Coulibaly", "AGENT", "AC", "Agent de l'Agence comptable : consultation (lecture seule)"),
    ("demandeur.demo", "Serge", "N'Guessan", "AGENT", "TECH", "Service demandeur (labo) : crée des demandes, n'accède pas au pôle financier"),
]
DG_COMPTE = ("dg.demo", "Directeur", "Général", "DG : accès complet, valide les circuits de niveau DG")


class Command(BaseCommand):
    help = "Crée les comptes de démonstration des rôles financiers (+ données d'exemple). DÉMO UNIQUEMENT."

    def add_arguments(self, parser):
        parser.add_argument("--password", default=DEFAULT_PASSWORD, help=f"Mot de passe commun (défaut : {DEFAULT_PASSWORD})")
        parser.add_argument("--sans-donnees", action="store_true", help="Ne créer que les comptes, sans validations ni données d'exemple")
        parser.add_argument("--force", action="store_true", help="Autoriser l'exécution quand DEBUG=False (déconseillé)")

    def handle(self, *args, **opts):
        if not settings.DEBUG and not opts["force"]:
            raise CommandError(
                "Refus : DEBUG=False (environnement de production ?). Ces comptes de démonstration ont un mot de passe connu. "
                "Relancez avec --force uniquement sur un environnement de recette."
            )
        call_command("setup_daaf_lot1", "--sans-tiers", verbosity=0)
        dirs = {
            "DAAF": Direction.objects.get(nom=NOM_DAAF),
            "SF": Direction.objects.get(nom=NOM_SF),
            "AC": Direction.objects.get(nom=NOM_AC),
            "TECH": Direction.objects.get_or_create(nom=NOM_TECH, defaults={"type_direction": "direction"})[0],
        }
        dg_dir = Direction.objects.filter(type_direction="direction_generale").first() or Direction.objects.create(
            nom="Direction Générale", type_direction="direction_generale")

        users = {}
        self.stdout.write("Comptes :")
        for username, prenom, nom, role, d, desc in COMPTES:
            users[username] = self._compte(username, prenom, nom, role, opts["password"], direction=dirs[d])
            self.stdout.write(f"  {username:<24} {desc}")
        u, prenom, nom, desc = DG_COMPTE
        users[u] = self._compte(u, prenom, nom, "DIRECTEUR", opts["password"], direction_generale=dg_dir)
        self.stdout.write(f"  {u:<24} {desc}")

        if not opts["sans_donnees"]:
            self._donnees(users)

        self.stdout.write(self.style.SUCCESS(
            f"\nPrêt. Connectez-vous sur l'application avec l'identifiant (ex. daaf.demo) ou daaf.demo@lanema.ci "
            f"et le mot de passe : {opts['password']}\n"
            "Pages : /daaf/administration, /daaf/validations, /kpi-daaf\n"
            "Rappel : DÉMONSTRATION uniquement, ne jamais lancer en production."
        ))

    def _compte(self, username, prenom, nom, role, password, **rattachement):
        user, created = User.objects.get_or_create(
            username=username, defaults={"email": f"{username}@lanema.ci", "first_name": prenom, "last_name": nom, "is_active": True})
        if created:
            user.set_password(password)
            user.save()
        UserProfile.objects.update_or_create(user=user, defaults={"role": role, **rattachement})
        user.refresh_from_db()
        return user

    def _donnees(self, users):
        from daaf_finance.models import Budget, Depense, Recette

        daaf, resp, demandeur = users["daaf.demo"], users["resp.financier.demo"], users["demandeur.demo"]
        today = date.today()

        for nom_t, typ, extra in (
            ("Papeterie Moderne Abidjan", "FOURNISSEUR", {"contact_nom": "M. Bamba", "telephone": "+225 27 20 00 00 01"}),
            ("CIE Électricité", "FOURNISSEUR", {"telephone": "+225 27 21 00 00 02"}),
            ("Laboratoire Partenaire SA", "CLIENT", {"ncc": "1234567A", "contact_nom": "Dr Diallo"}),
        ):
            Tiers.objects.get_or_create(raison_sociale=nom_t, defaults={"type_tiers": typ, **extra})
        eur = Devise.objects.filter(code="EUR").first()
        if eur:
            TauxChange.objects.get_or_create(devise=eur, date_effet=today, defaults={"taux": "655.957"})

        if not Delegation.objects.filter(motif="DÉMO : congé annuel").exists():
            Delegation.objects.create(delegant=daaf, delegataire=resp, date_debut=today, date_fin=today + timedelta(days=10), motif="DÉMO : congé annuel")

        circuit = CircuitValidation.objects.get(code="DEPENSE")
        if not circuit.instances.filter(objet_ref__startswith="DEMO-").exists():
            engine.demarrer(circuit, objet_type="demo", objet_ref="DEMO-001", libelle="Achat de réactifs de laboratoire", montant=4850000, demandeur=demandeur)
            engine.demarrer(circuit, objet_type="demo", objet_ref="DEMO-002", libelle="Remplacement du groupe électrogène", montant=12500000, demandeur=demandeur)
            ok = engine.demarrer(circuit, objet_type="demo", objet_ref="DEMO-003", libelle="Maintenance climatisation salle d'essais", montant=1200000, demandeur=demandeur)
            engine.decider(ok, daaf, "APPROUVE")
            ko = engine.demarrer(circuit, objet_type="demo", objet_ref="DEMO-004", libelle="Mission de terrain Yamoussoukro", montant=650000, demandeur=demandeur)
            engine.decider(ko, daaf, "REJETE", "Crédit insuffisant sur la ligne missions")
            par_deleg = engine.demarrer(circuit, objet_type="demo", objet_ref="DEMO-005", libelle="Abonnement internet fibre", montant=380000, demandeur=demandeur)
            engine.decider(par_deleg, resp, "APPROUVE", "Validé par délégation")

        if not Budget.objects.filter(annee=str(today.year), montant_prevu=95000000).exists():
            for d, cat, p, e, r in (
                (Direction.objects.get(nom=NOM_DAAF), "FONCTIONNEMENT", 95e6, 61e6, 48e6),
                (Direction.objects.get(nom=NOM_TECH), "FONCTIONNEMENT", 180e6, 132e6, 101e6),
                (Direction.objects.get(nom=NOM_TECH), "INVESTISSEMENT", 220e6, 90e6, 40e6),
            ):
                Budget.objects.create(direction=d, annee=str(today.year), categorie=cat, montant_prevu=p, montant_engage=e, montant_realise=r)
        if not Depense.objects.filter(fournisseur_nom="DÉMO Papeterie").exists():
            cats = ["FONCTIONNEMENT", "MAINTENANCE", "CARBURANT", "ELECTRICITE_EAU", "TELECOM"]
            for m in range(12):
                jour = today.replace(day=15) - timedelta(days=30 * m)
                for k in range(3):
                    Depense.objects.create(categorie=cats[(m + k) % 5], montant=(500 + 350 * ((m * 3 + k) % 9)) * 1000, date_engagement=jour,
                                           fournisseur_nom=["DÉMO Papeterie", "CIE Électricité", "Total CI"][k], statut="PAYEE")
                Recette.objects.create(montant=(900 + 400 * (m % 6)) * 1000, date_emission=jour - timedelta(days=10), date_encaissement=jour,
                                       statut="ENCAISSEE", client_nom=f"Client démo {m}")
                if m % 4 == 0:
                    Recette.objects.create(montant=(700 + 300 * m) * 1000, date_emission=jour, statut="EMISE", client_nom=f"Client démo impayé {m}")
        self.stdout.write("Données d'exemple : tiers, délégation, 5 demandes de validation, budgets, dépenses et recettes.")
