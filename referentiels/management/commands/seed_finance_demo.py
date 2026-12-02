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
    ("chef.labo.demo", "Kouamé", "Brou", "DIRECTEUR", "TECH", "Directeur du labo : soumet les besoins budgétaires de sa direction"),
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
            "Pages : /directions-360/daaf (KPI DAAF, Gestion DAAF : budget, validations, administration)\n"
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
        from daaf_finance.models import Depense, Recette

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
        self._budget(users)
        self._depenses(users)
        self._recettes(users)
        self._tresorerie(users)
        self._comptabilite(users)
        self._marches(users)
        self._patrimoine(users)
        self._stocks(users)
        self._personnel(users)
        self._analytique(users)
        self._pilotage(users)
        self.stdout.write("Données d'exemple : tiers, délégation, 5 demandes de validation, budgets, dépenses et recettes.")

    def _budget(self, users):
        """Budget de l'exercice courant (Lot 2) : propositions, budget validé, exécution, virement en attente."""
        from budget import services
        from budget.models import Dotation, LigneBudgetaire, PropositionBudgetaire
        from comptabilite_ecritures.models import CompteComptable
        from referentiels.models import ExerciceBudgetaire

        ex = ExerciceBudgetaire.objects.filter(est_courant=True).first()
        if ex is None or LigneBudgetaire.objects.filter(exercice=ex).exists():
            return
        daaf, resp, dg, chef = users["daaf.demo"], users["resp.financier.demo"], users["dg.demo"], users["chef.labo.demo"]
        d_daaf, d_sf, d_tech = (Direction.objects.get(nom=n) for n in (NOM_DAAF, NOM_SF, NOM_TECH))
        c = lambda n: CompteComptable.objects.filter(numero=n).first()

        # propositions (certaines déjà arbitrées) - elles restent visibles dans l'onglet Préparation
        for d, lib, nat, mt, statut, arb in (
            (d_tech, "Réactifs et consommables de laboratoire", "FONCTIONNEMENT", 48000000, "SOUMISE", None),
            (d_tech, "Remplacement de la chambre climatique", "INVESTISSEMENT", 65000000, "AJUSTEE", 52000000),
            (d_daaf, "Mission d'audit externe", "FONCTIONNEMENT", 9000000, "REJETEE", None),
        ):
            PropositionBudgetaire.objects.create(exercice=ex, direction=d, libelle=lib, nature=nat, montant_demande=mt, statut=statut,
                                                 montant_arbitre=arb, soumis_par=chef, justification="DÉMO", commentaire_arbitrage="Hors enveloppe" if statut == "REJETEE" else "")

        lignes = []
        for d, lib, nat, cpt, mt in (
            (d_tech, "Réactifs et consommables", "FONCTIONNEMENT", "60", 38000000), (d_tech, "Maintenance des équipements", "FONCTIONNEMENT", "62", 24000000),
            (d_tech, "Énergie et fluides", "FONCTIONNEMENT", "60", 18000000), (d_tech, "Équipements de laboratoire", "INVESTISSEMENT", "24", 90000000),
            (d_daaf, "Fournitures de bureau", "FONCTIONNEMENT", "60", 12000000), (d_daaf, "Télécommunications", "FONCTIONNEMENT", "62", 9000000),
            (d_daaf, "Frais de mission", "FONCTIONNEMENT", "63", 7000000), (d_sf, "Frais bancaires et assurances", "FONCTIONNEMENT", "63", 5000000),
        ):
            lignes.append((LigneBudgetaire.objects.create(exercice=ex, libelle=lib, direction=d, nature=nat, compte=c(cpt)), mt))
        v = services.creer_version(ex, "INITIAL", resp)
        for l, mt in lignes:
            Dotation.objects.create(version=v, ligne=l, montant=mt)
        services.soumettre_version(v, resp)
        engine.decider(v.instance_validation, daaf, "APPROUVE")
        engine.decider(v.instance_validation, dg, "APPROUVE")

        # exécution : engagements, liquidations, ordonnancements, paiements
        from budget.models import MouvementExecution
        today = date.today()
        plan = {0: (31000000, 24000000, 22000000, 20000000), 1: (15000000, 11000000, 9000000, 9000000), 2: (14000000, 13000000, 13000000, 12000000),
                3: (40000000, 20000000, 15000000, 10000000), 4: (8000000, 6500000, 6500000, 6500000), 5: (6000000, 5000000, 4500000, 4500000),
                6: (4000000, 3000000, 2000000, 1500000)}
        for i, vals in plan.items():
            for k, typ in enumerate(("ENGAGEMENT", "LIQUIDATION", "ORDONNANCEMENT", "PAIEMENT")):
                MouvementExecution.objects.create(ligne=lignes[i][0], type_mouvement=typ, montant=vals[k], date_mouvement=today - timedelta(days=20 * (4 - k)),
                                                  reference=f"DÉMO-{typ[:3]}-{i}", saisi_par=resp)
        services.demander_virement(ex, lignes[3][0], lignes[2][0], 4000000, "DÉMO : renforcer la ligne énergie", resp)
        services.synchroniser_kpi(ex)


    def _depenses(self, users):
        """Dossiers de dépense (Lot 3) à tous les stades du circuit, pour parcourir les écrans de chaque rôle."""
        from django.core.files.base import ContentFile

        from budget.models import LigneBudgetaire
        from expenses import services as ex
        from expenses.models import DepenseRecurrente, DossierDepense, PieceDossier

        if DossierDepense.objects.exists():
            return
        daaf, resp, ac, chef, agent = users["daaf.demo"], users["resp.financier.demo"], users["agent.comptable.demo"], users["chef.labo.demo"], users["demandeur.demo"]
        ligne = lambda libelle: LigneBudgetaire.objects.filter(libelle=libelle).first()
        if ligne("Équipements de laboratoire") is None:
            return
        # le directeur du labo est le supérieur du demandeur (1re étape du circuit)
        profil = agent.profile
        profil.superieur_direct = chef
        profil.save()
        agent.refresh_from_db()
        fournisseur = Tiers.objects.filter(type_tiers="FOURNISSEUR").first()

        def nouveau(objet, montant, libelle_ligne, typ="FONCTIONNEMENT", jusqu="BROUILLON"):
            d = ex.creer_dossier(agent, type_depense=typ, objet=objet, montant_estime=montant, ligne=ligne(libelle_ligne), justification="DÉMO")
            if jusqu == "BROUILLON":
                return d
            ex.soumettre(d, agent)
            if jusqu == "EN_VALIDATION":
                return d
            engine.decider(d.instance_validation, chef, "APPROUVE")
            engine.decider(d.instance_validation, daaf, "APPROUVE")
            d.refresh_from_db()
            if jusqu == "VALIDE":
                return d
            ex.engager(d, resp)
            if jusqu == "ENGAGE":
                return d
            if typ in ex.AVEC_COMMANDE:
                ex.commander(d, resp, fournisseur, f"BC-DEMO-{d.pk}")
            if jusqu == "COMMANDE":
                return d
            ex.certifier(d, chef, commentaire="Livraison conforme")
            if jusqu == "SERVICE_FAIT":
                return d
            if typ in ex.AVEC_COMMANDE:
                PieceDossier.objects.create(dossier=d, type_piece="FACTURE", libelle="Facture démo.pdf", fichier=ContentFile(b"%PDF-1.4 demo", name="facture_demo.pdf"), ajoute_par=resp)
            ex.liquider(d, resp, f"FAC-DEMO-{d.pk}", date.today())
            if jusqu == "LIQUIDE":
                return d
            ex.ordonnancer(d, resp)
            engine.decider(d.instance_validation, daaf, "APPROUVE")
            d.refresh_from_db()
            return d

        nouveau("Acquisition d'une centrifugeuse de paillasse", 1800000, "Équipements de laboratoire", "ACHAT", "BROUILLON")
        nouveau("Réactifs pour essais de corrosion", 950000, "Réactifs et consommables", "ACHAT", "EN_VALIDATION")
        nouveau("Maintenance annuelle du spectromètre", 1400000, "Maintenance des équipements", "PRESTATION", "VALIDE")
        nouveau("Consommables de laboratoire (lot 3)", 600000, "Réactifs et consommables", "ACHAT", "COMMANDE")
        nouveau("Mission de terrain à Bouaké", 450000, "Frais de mission", "MISSION", "SERVICE_FAIT")
        nouveau("Abonnement logiciel qualité", 380000, "Télécommunications", "FONCTIONNEMENT", "LIQUIDE")
        nouveau("Fournitures de bureau du trimestre", 520000, "Fournitures de bureau", "ACHAT", "ORDONNANCE")
        a_transmettre = nouveau("Électricité du laboratoire - octobre", 900000, "Énergie et fluides", "FONCTIONNEMENT", "ORDONNANCE")
        transmis = nouveau("Entretien des climatiseurs", 700000, "Maintenance des équipements", "PRESTATION", "ORDONNANCE")
        paye = nouveau("Télécommunications - septembre", 310000, "Télécommunications", "FONCTIONNEMENT", "ORDONNANCE")
        rejete = nouveau("Carburant des véhicules de service", 640000, "Frais de mission", "FONCTIONNEMENT", "ORDONNANCE")
        ex.transmettre([transmis, paye, rejete], resp, "Bordereau de démonstration")
        ex.prendre_en_charge(paye, ac)
        ex.payer(paye, ac, reference="VIR-DEMO-001")
        ex.rejeter_ac(rejete, ac, "Pièce justificative illisible")
        del a_transmettre  # reste « ordonnancé » : prêt à être transmis par le Service financier

        if not DepenseRecurrente.objects.exists():
            DepenseRecurrente.objects.create(libelle="Abonnement internet fibre", type_depense="FONCTIONNEMENT", direction=Direction.objects.get(nom=NOM_TECH), demandeur=agent,
                                             ligne=ligne("Télécommunications"), montant=380000, periodicite="MENSUELLE", prochaine_echeance=date.today() + timedelta(days=5))
        self.stdout.write("Dépenses : 11 dossiers à tous les stades du circuit + 1 dépense récurrente.")

    def _recettes(self, users):
        """Catalogue, devis et titres de recettes (Lot 4) à tous les stades, avec impayés et relances."""
        from django.contrib.auth.models import User as DjUser

        from facturation.models import Facture
        from revenue import services as rv
        from revenue.models import Prestation, Tarif, TitreRecette

        if Prestation.objects.exists():
            return
        daaf, resp, ac, chef = users["daaf.demo"], users["resp.financier.demo"], users["agent.comptable.demo"], users["chef.labo.demo"]
        today = date.today()
        labo = Direction.objects.get(nom=NOM_TECH)
        dmct = Direction.objects.get_or_create(nom="Direction de la Métrologie et des Contrôles Techniques", defaults={"type_direction": "direction"})[0]
        dfir = Direction.objects.get_or_create(nom="Direction de la Formation, de l'Innovation et de la Recherche", defaults={"type_direction": "direction"})[0]
        from comptabilite_ecritures.models import CompteComptable
        c706 = CompteComptable.objects.filter(numero="706").first()

        catalogue = {}
        for cle, lib, cat, direction, unite, tarif in (
            ("eau", "Analyse physico-chimique d'une eau", "ESSAIS", labo, "échantillon", 45000), ("corrosion", "Essai de corrosion (brouillard salin)", "ESSAIS", labo, "essai", 120000),
            ("balance", "Étalonnage de balance", "ETALONNAGE", dmct, "instrument", 35000), ("incendie", "Formation sécurité incendie", "FORMATION", dfir, "jour", 250000),
            ("metro", "Formation en métrologie de base", "FORMATION", dfir, "jour", 300000),
        ):
            p = Prestation.objects.create(libelle=lib, categorie=cat, direction=direction, unite=unite, compte=c706)
            Tarif.objects.create(prestation=p, date_effet=date(today.year, 1, 1), montant_ht=tarif, motif="Grille tarifaire DÉMO", cree_par=resp)
            catalogue[cle] = p

        clients = {n: Tiers.objects.get_or_create(raison_sociale=n, defaults={"type_tiers": "CLIENT", "telephone": "+225 07 00 00 00 00"})[0]
                   for n in ("Société Ivoirienne de Brasserie", "Port Autonome d'Abidjan", "Groupe Scolaire Les Lauriers", "Cimenterie du Nord")}
        cl = list(clients.values())

        def devis(user, client, direction, objet, lignes, jusqu):
            d = rv.creer_devis(user, tiers=client, direction=direction, objet=objet, lignes=lignes)
            if jusqu == "BROUILLON":
                return d
            rv.soumettre_devis(d, user)
            if jusqu == "EN_VALIDATION":
                return d
            engine.decider(d.instance_validation, daaf, "APPROUVE")
            d.refresh_from_db()
            for etat in ("ENVOYE", "ACCEPTE", "FACTURE"):
                if jusqu == d.statut:
                    break
                if etat == "FACTURE":
                    return rv.emettre_depuis_devis(d, resp)
                rv.transition_devis(d, (d.statut,), etat)
            return d

        L = lambda cle, q=1, r=0: {"prestation": catalogue[cle].pk, "quantite": q, "remise_pct": r}
        devis(chef, cl[0], labo, "Analyses des eaux de process - campagne mensuelle", [L("eau", 12)], "BROUILLON")
        devis(chef, cl[1], labo, "Essais de corrosion sur structures portuaires", [L("corrosion", 6, 5)], "EN_VALIDATION")
        devis(resp, cl[2], dfir, "Formation incendie du personnel", [L("incendie", 2)], "VALIDE")
        devis(resp, cl[3], dmct, "Étalonnage du parc de balances", [L("balance", 20, 10)], "ACCEPTE")

        def titre_pec(client, direction, objet, lignes):
            t = devis(resp, client, direction, objet, lignes, "FACTURE")
            rv.transmettre([t], resp)
            rv.prendre_en_charge(t, ac)
            t.refresh_from_db()
            return t

        # à transmettre / chez l'Agence comptable
        devis(resp, cl[0], dfir, "Formation en métrologie - session de novembre", [L("metro", 3)], "FACTURE")
        t_trans = devis(resp, cl[1], labo, "Analyses d'eaux de forage", [L("eau", 8)], "FACTURE")
        rv.transmettre([t_trans], resp)
        # impayé échu depuis 12 jours : relance de niveau 1 suggérée
        t1 = titre_pec(cl[2], dfir, "Formation incendie - session d'octobre", [L("incendie", 1)])
        TitreRecette.objects.filter(pk=t1.pk).update(date_emission=today - timedelta(days=42), date_echeance=today - timedelta(days=12))
        # impayé échu depuis 50 jours avec une relance déjà faite
        t2 = titre_pec(cl[3], labo, "Essais de corrosion - lot 7", [L("corrosion", 4)])
        TitreRecette.objects.filter(pk=t2.pk).update(date_emission=today - timedelta(days=80), date_echeance=today - timedelta(days=50))
        t2.refresh_from_db()
        rv.enregistrer_relance(t2, resp, 1, "EMAIL")
        # acompte autorisé, puis solde partiel
        t3 = titre_pec(cl[0], dmct, "Étalonnage de balances - site de Yopougon", [L("balance", 10)])
        rv.autoriser_acompte(t3, True)
        rv.encaisser(t3, ac, 150000, mode="CHEQUE", reference="CHQ-DEMO-1")
        # titre soldé
        t4 = titre_pec(cl[1], labo, "Analyses d'eaux - contrat annuel", [L("eau", 5)])
        rv.encaisser(t4, ac, mode="VIREMENT", reference="VIR-DEMO-7")
        # avoir en attente de validation sur un titre en cours
        t5 = titre_pec(cl[2], dfir, "Formation en métrologie - session de septembre", [L("metro", 1)])
        rv.demander_avoir(t5, resp, 30000, "Participant absent : geste commercial")
        # facture du laboratoire réglée (rattachée à un titre, prise en charge automatique)
        client_labo = DjUser.objects.get_or_create(username="client.labo.demo", defaults={"email": "client.labo.demo@lanema.ci", "first_name": "Client", "last_name": "Laboratoire"})[0]
        f = Facture.objects.create(numero="FAC-DEMO-LABO", client=client_labo, montant_ht=250000, montant_ttc=295000, statut="PAYEE", mode_paiement="CHEQUE",
                                   reference_paiement="CHQ-LABO-1", date_paiement=today, paiement_valide=True)
        rv.titre_depuis_facture(f)
        self.stdout.write("Recettes : catalogue de 5 prestations, 4 devis, titres à tous les stades (dont 2 impayés échus), 1 avoir en attente, 1 facture du laboratoire rattachée.")

    def _tresorerie(self, users):
        """Comptes, caisse, mouvements, relevé à rapprocher, prévisions et alertes (Lot 5)."""
        from decimal import Decimal

        from django.core.files.uploadedfile import SimpleUploadedFile

        from comptabilite_caisse.models import Caisse
        from comptabilite_ecritures.models import CompteComptable
        from comptabilite_tresorerie.models import CompteBancaire, MouvementBancaire
        from referentiels.models import Parametre
        from treasury import services as ts
        from treasury.models import PrevisionManuelle

        if CompteBancaire.objects.exists():
            return
        ac, agent_ac, resp = users["agent.comptable.demo"], users["agent.ac.demo"], users["resp.financier.demo"]
        today = date.today()
        c521, c571 = CompteComptable.objects.filter(numero="521").first(), CompteComptable.objects.filter(numero="571").first()
        Parametre.objects.filter(cle="seuil_tresorerie_minimum").update(valeur="25000000")  # démonstration : fixe un seuil pour faire apparaître les alertes

        banque = CompteBancaire.objects.create(nom_banque="Banque partenaire (démo)", numero_compte="CI93 0001 0000 123456789012", intitule="Compte courant LANEMA", type_compte="BANQUE",
                                               solde_initial=Decimal("180000000"), seuil_alerte=Decimal("30000000"), compte_comptable=c521, date_ouverture=date(today.year - 3, 1, 1))
        CompteBancaire.objects.create(nom_banque="Trésor public (démo)", numero_compte="TP-0001-DEPOT", intitule="Compte de dépôt au Trésor", type_compte="TRESOR",
                                      solde_initial=Decimal("40000000"), seuil_alerte=Decimal("5000000"), compte_comptable=c521)
        caisse = Caisse.objects.create(nom="Caisse principale (réception)", responsable=agent_ac, solde_initial=Decimal("300000"), plafond=Decimal("1500000"),
                                       seuil_alerte=Decimal("100000"), compte_comptable=c571)

        # flux métier : tous les paiements, et deux des trois encaissements, rattachés au compte bancaire ; le dernier reste « à rattacher »
        flux = ts.flux_a_rattacher()
        paiements = [f for f in flux if f["flux_type"] == "PAIEMENT"]
        encaissements = [f for f in flux if f["flux_type"] == "ENCAISSEMENT"]
        for f in paiements + encaissements[1:]:
            ts.rattacher_flux(ac, f["flux_type"], f["flux_id"], compte=banque)

        m = lambda sens, mt, jours, lib, ref="": ts.mouvement_bancaire(ac, banque, sens, mt, today - timedelta(days=jours), lib, ref)
        m("CREDIT", 85000, 20, "INTERETS CREDITEURS", "INT-T3")
        frais = m("DEBIT", 15000, 20, "FRAIS DE TENUE DE COMPTE", "FRAIS-T3")
        ts.virement_interne(ac, 500000, today - timedelta(days=10), "Approvisionnement de la caisse", compte_source=banque, caisse_cible=caisse)
        ts.mouvement_caisse(agent_ac, caisse, "ENTREE", 180000, "Règlement en espèces - frais de dossier", "CAISSE-001")
        ts.mouvement_caisse(agent_ac, caisse, "SORTIE", 45000, "Achat de fournitures de bureau", "CAISSE-002")
        ts.arreter_caisse(ac, caisse, ts.solde_caisse(caisse), "Arrêté mensuel conforme")

        # relevé bancaire à rapprocher : 3 paiements + les frais du compte + une opération inconnue (agios)
        lignes = ["Date;Libellé;Référence;Débit;Crédit"]
        for mv in MouvementBancaire.objects.filter(compte=banque, source="PAIEMENT").order_by("date_mouvement")[:3]:
            lignes.append(f"{mv.date_mouvement:%d/%m/%Y};{mv.libelle[:40]};{mv.reference};{mv.montant:.0f};")
        lignes.append(f"{frais.date_mouvement:%d/%m/%Y};FRAIS DE TENUE DE COMPTE;FRAIS-T3;15000;")
        lignes.append(f"{(today - timedelta(days=5)):%d/%m/%Y};AGIOS TRIMESTRIELS;;4200;")
        fichier = SimpleUploadedFile("releve_demo.csv", "\n".join(lignes).encode("utf-8"), content_type="text/csv")
        releve, _ = ts.importer_releve(ac, banque, fichier)
        ts.ouvrir_rapprochement(releve)
        ts.rapprocher_auto(releve)

        PrevisionManuelle.objects.create(sens="DECAISSEMENT", date_prevue=today + timedelta(days=25), montant=12000000, libelle="Impôts et taxes du trimestre", categorie="Impôts et taxes", cree_par=resp)
        PrevisionManuelle.objects.create(sens="ENCAISSEMENT", date_prevue=today + timedelta(days=50), montant=45000000, libelle="Subvention d'investissement attendue", categorie="Subvention", cree_par=resp)
        self.stdout.write("Trésorerie : 2 comptes, 1 caisse, mouvements, 1 relevé à rapprocher, 1 flux à rattacher, 2 prévisions et un seuil minimum de 25 000 000 FCFA.")

    def _comptabilite(self, users):
        """Écritures automatiques validées, quelques brouillons, une écriture manuelle et une poursuite (Lot 6)."""
        from datetime import date

        from comptabilite_ecritures.models import CompteComptable, JournalComptable
        from public_accounting import services as cs
        from public_accounting.models import Ecriture, PoursuiteRecouvrement
        from revenue.models import TitreRecette

        if Ecriture.objects.exists():
            return
        ac = users["agent.comptable.demo"]
        today = date.today()
        rapport = cs.generer_auto(ac, today)
        ids = list(Ecriture.objects.filter(statut="BROUILLON").order_by("date_ecriture", "id").values_list("id", flat=True))
        garder = ids[-3:]  # on laisse les plus récentes en brouillon pour la démonstration
        ok, erreurs = cs.valider_lot(ac, [i for i in ids if i not in garder])
        c = lambda n: CompteComptable.objects.filter(numero=n).first()
        if c("624") and c("521") and JournalComptable.objects.filter(code="OD").exists():
            e = cs.creer_ecriture(ac, journal=JournalComptable.objects.get(code="OD"), date_ecriture=today, libelle="Frais bancaires du trimestre (démo)",
                                  lignes=[{"compte": c("631") or c("624"), "debit": 15000}, {"compte": c("521"), "credit": 15000}])
            cs.valider_ecriture(ac, e)
        titre = TitreRecette.objects.filter(statut="PRIS_EN_CHARGE", date_echeance__lt=today).first()
        if titre and not PoursuiteRecouvrement.objects.exists():
            cs.enregistrer_poursuite(ac, titre, "MISE_EN_DEMEURE", "Courrier de mise en demeure envoyé (démo)")
        self.stdout.write(f"Comptabilité : {rapport['creees']} écriture(s) générée(s), {ok} validée(s), {len(garder)} laissée(s) en brouillon{', erreurs: ' + str(len(erreurs)) if erreurs else ''}.")

    def _marches(self, users):
        """Besoins, plan, marchés à différents stades, contrat en exécution et fournisseurs qualifiés (Lot 7)."""
        from datetime import timedelta
        from decimal import Decimal

        from budget.models import LigneBudgetaire
        from expenses import services as dep
        from procurement import services as ps
        from procurement.models import Garantie, Marche
        from referentiels.models import ExerciceBudgetaire, Tiers
        from workflow import engine

        if Marche.objects.exists():
            return
        daaf, resp, chef = users["daaf.demo"], users["resp.financier.demo"], users["chef.labo.demo"]
        ex = ExerciceBudgetaire.objects.filter(est_courant=True).first()
        direction = chef.profile.direction
        today = date.today()
        four = []
        for nom_f, ville in (("DÉMO Réactifs Afrique", "Abidjan"), ("DÉMO Équipements Scientifiques", "Abidjan"), ("DÉMO Services Généraux", "Yamoussoukro")):
            t, _ = Tiers.objects.get_or_create(raison_sociale=nom_f, defaults={"type_tiers": "FOURNISSEUR", "ville": ville, "ncc": f"{abs(hash(nom_f)) % 10**7:07d}A"})
            four.append(t)
        ps.qualifier_fournisseur(four[0], resp, "AGREE", categories="Réactifs et consommables", regularite_fiscale_jusqu=today + timedelta(days=20), regularite_sociale_jusqu=today + timedelta(days=200))
        ps.qualifier_fournisseur(four[1], resp, "AGREE", categories="Équipements de laboratoire", regularite_fiscale_jusqu=today + timedelta(days=300))
        ps.evaluer_fournisseur(four[0], resp, 4, commentaire="Livraisons conformes et dans les délais")
        ligne = LigneBudgetaire.objects.filter(exercice=ex, direction=direction).first() or LigneBudgetaire.objects.filter(exercice=ex).first()

        b1 = ps.creer_besoin(chef, objet="Renouvellement de la verrerie de laboratoire", montant_estime=4500000, direction=direction, nature="FOURNITURES", periode_souhaitee="T3")
        ps.creer_besoin(chef, objet="Étalonnage externe des balances", montant_estime=1800000, direction=direction, nature="SERVICES")
        b3 = ps.creer_besoin(chef, objet="Acquisition d'un spectromètre", montant_estime=38000000, direction=direction, nature="FOURNITURES", periode_souhaitee="T4")
        ps.decider_besoin(b1, resp, "RETENU")
        ps.decider_besoin(b3, resp, "RETENU")
        ligne_plan = ps.integrer_au_plan(b1, resp, procedure="DEMANDE_COTATION", date_lancement_prevue=today + timedelta(days=15))
        ps.creer_marche(resp, ligne=ligne_plan, ligne_budgetaire=ligne)

        # Marché en exécution
        m = ps.creer_marche(resp, objet="Fourniture de réactifs chimiques 2026", montant_estime=12000000, direction=direction, exercice=ex, procedure="AOO", nature="FOURNITURES")
        ps.lancer(m, resp, today, "AO-2026-014", today - timedelta(days=45))
        o1 = ps.enregistrer_offre(m, resp, four[0], 11200000, today)
        o2 = ps.enregistrer_offre(m, resp, four[1], 11900000, today)
        ps.cloturer_offres(m, resp)
        ps.evaluer(m, resp, [{"offre": o1.pk, "note_technique": 84}, {"offre": o2.pk, "note_technique": 78}])
        ps.proposer_attribution(m, resp, o1)
        m.refresh_from_db()
        engine.decider(m.instance_validation, daaf, "APPROUVE")
        m.refresh_from_db()
        c = ps.contractualiser(m, resp, today - timedelta(days=30), delai_execution_jours=60, taux_penalite_jour=Decimal("0.1"), plafond_penalite_pct=Decimal("10"), taux_retenue_garantie=Decimal("5"))
        ps.demarrer_execution(m, resp, today - timedelta(days=30))
        Garantie.objects.create(contrat=c, type_garantie="BONNE_EXECUTION", montant=1120000, emetteur="Banque démo", reference="GBE-0042", date_emission=today - timedelta(days=30), date_echeance=today + timedelta(days=20))
        cmd = ps.passer_commande(c, resp, "CMD-2026-001", "Première livraison de réactifs", 6000000, today - timedelta(days=28), today - timedelta(days=5))
        ps.enregistrer_livraison(cmd, resp, 4000000, today - timedelta(days=10), "BL-7781")
        d = dep.creer_dossier(chef, type_depense="ACHAT", objet="Règlement de la première livraison de réactifs", montant_estime=4000000, marche=m)

        # Marché en évaluation (3 offres)
        m2 = ps.creer_marche(resp, objet="Maintenance des équipements de laboratoire", montant_estime=8000000, direction=direction, exercice=ex, procedure="AOO", nature="SERVICES")
        ps.lancer(m2, resp, today - timedelta(days=2), "AO-2026-019", today - timedelta(days=30))
        offres = [ps.enregistrer_offre(m2, resp, t, mt, today - timedelta(days=3)) for t, mt in zip(four, (7600000, 7900000, 7200000))]
        ps.cloturer_offres(m2, resp)
        ps.evaluer(m2, resp, [{"offre": offres[0].pk, "note_technique": 88}, {"offre": offres[1].pk, "note_technique": 81}, {"offre": offres[2].pk, "recevable": False, "motif_rejet": "Attestation fiscale non fournie"}])

        # Marché lancé, délai d'offres dépassé (génère une alerte)
        m3 = ps.creer_marche(resp, objet="Gardiennage des sites 2026-2027", montant_estime=15000000, direction=direction, exercice=ex, procedure="DEMANDE_COTATION", nature="SERVICES")
        ps.lancer(m3, resp, today + timedelta(days=1), "DC-2026-007", today - timedelta(days=7))
        ps.enregistrer_offre(m3, resp, four[2], 14200000, today)
        Marche.objects.filter(pk=m3.pk).update(date_limite_offres=today - timedelta(days=1))
        self.stdout.write(f"Marchés : 3 besoins, 1 ligne de plan, 4 marchés (en exécution avec contrat, garantie et dépense {d.numero}, en évaluation, en réception d'offres, en préparation), 3 fournisseurs.")


    def _patrimoine(self, users):
        """Registre d'immobilisations, localisations, maintenances, dotations, sorties et un inventaire en cours (Lot 8)."""
        from datetime import timedelta

        from assets import services as pa
        from assets.models import CategorieImmobilisation, Immobilisation, Localisation
        from referentiels.models import ExerciceBudgetaire, Tiers
        from workflow import engine

        if Immobilisation.objects.exists():
            return
        daaf, resp, chef, agent = users["daaf.demo"], users["resp.financier.demo"], users["chef.labo.demo"], users["demandeur.demo"]
        ex = ExerciceBudgetaire.objects.filter(est_courant=True).first()
        today = date.today()
        direction = chef.profile.direction
        pa.seed_categories()
        cat = {c.code: c for c in CategorieImmobilisation.objects.all()}
        site = Localisation.objects.create(code="SITE-1", libelle="Siège LANEMA", type_localisation="SITE")
        bat = Localisation.objects.create(code="BAT-A", libelle="Bâtiment A", type_localisation="BATIMENT", parent=site)
        labo = Localisation.objects.create(code="LAB-1", libelle="Laboratoire de chimie", type_localisation="SALLE", parent=bat)
        metro = Localisation.objects.create(code="LAB-2", libelle="Laboratoire de métrologie", type_localisation="SALLE", parent=bat)
        bureau = Localisation.objects.create(code="BUR-1", libelle="Bureau du chef de laboratoire", type_localisation="BUREAU", parent=bat)
        fourn = Tiers.objects.filter(type_tiers="FOURNISSEUR").first()
        an = ex.date_debut.year

        def bien(nom, code, valeur, debut, loc, resp_=None, **kw):
            return pa.creer_immobilisation(resp, designation=nom, categorie=cat[code], date_acquisition=debut, valeur_acquisition=valeur, direction=direction, localisation=loc,
                                           responsable=resp_, fournisseur=fourn, **kw)

        spectro = bien("Spectromètre d'absorption atomique", "LABO", 38500000, date(an, 1, 15), labo, chef, marque="Agilent", modele="240FS", numero_serie="AA-240-8831", garantie_fin=today + timedelta(days=20))
        balance = bien("Balance analytique de précision", "LABO", 2400000, date(an - 1, 6, 1), labo, chef, marque="Mettler Toledo", numero_serie="MT-77120", garantie_fin=today - timedelta(days=10))
        four = bien("Four de calcination", "LABO", 4800000, date(an - 2, 3, 10), metro, chef)
        bien("Ordinateur portable de direction", "INFO", 950000, date(an, 3, 5), bureau, chef, marque="Dell", modele="Latitude 5440")
        vieux = bien("Poste de travail laboratoire", "INFO", 620000, date(an - 3, 2, 1), labo, agent)
        mobilier = bien("Bureau de direction et fauteuil", "MOBILIER", 780000, date(an - 1, 9, 12), bureau, chef)
        bien("Véhicule utilitaire Toyota Hilux", "TRANSPORT", 24500000, date(an - 1, 11, 3), site, chef, numero_serie="AHTFR22G600123456")
        bien("Terrain du siège (parcelle A12)", "TERRAIN", 150000000, date(an - 5, 1, 1), site)
        bien("Étuve de séchage", "LABO", 1800000, date(an, 4, 20), None)

        pa.planifier_maintenance(spectro, resp, date_prevue=today + timedelta(days=12), description="Maintenance préventive annuelle", type_maintenance="PREVENTIVE", periodicite_jours=365)
        m2 = pa.planifier_maintenance(balance, resp, date_prevue=today - timedelta(days=6), description="Étalonnage et vérification", type_maintenance="PREVENTIVE")
        fait = pa.planifier_maintenance(four, resp, date_prevue=today - timedelta(days=40), description="Remplacement des résistances", type_maintenance="CORRECTIVE")
        pa.demarrer_maintenance(fait, resp, today - timedelta(days=39))
        pa.terminer_maintenance(fait, resp, 320000, today - timedelta(days=36))
        pa.demarrer_maintenance(m2, resp, today - timedelta(days=1))
        pa.constater_depreciation(four, resp, 350000, "Perte de performance constatée après réparation")

        pa.calculer_dotations(ex, resp)
        pa.demander_sortie(vieux, resp, "REFORME", today, "Matériel obsolète, hors d'usage")
        cession = pa.demander_sortie(mobilier, resp, "CESSION", today, "Remplacement du mobilier", 150000, "Agent public")
        engine.decider(cession.instance_validation, daaf, "APPROUVE")
        inv = pa.ouvrir_inventaire(resp, f"Inventaire du laboratoire de chimie {an}", ex, localisation=labo)
        pa.pointer(inv, resp, immobilisation=spectro)
        self.stdout.write(f"Patrimoine : {Immobilisation.objects.count()} immobilisations, 5 localisations, maintenances, dotations calculées, 1 réforme en validation, "
                          "1 cession à comptabiliser et 1 inventaire en cours.")


    def _stocks(self, users):
        """Magasins, articles, lots, entrées, sorties par service, transferts, demandes et un inventaire (Lot 9)."""
        from datetime import timedelta
        from decimal import Decimal

        from core.models import Direction
        from inventory import services as st
        from inventory.models import ArticleStock, CategorieStock, Magasin
        from referentiels.models import Tiers

        if ArticleStock.objects.exists():
            return
        resp, mag, chef, agent = users["resp.financier.demo"], users["agent.financier.demo"], users["chef.labo.demo"], users["demandeur.demo"]
        today = date.today()
        st.seed_stock()
        central, labo = Magasin.objects.get(code="MAG-CENTRAL"), Magasin.objects.get(code="MAG-LABO")
        central.responsable = resp
        central.save()
        central.agents.add(mag)
        labo.responsable = resp
        labo.save()
        labo.agents.add(mag, chef)
        cat = {c.code: c for c in CategorieStock.objects.all()}
        fourn = Tiers.objects.filter(type_tiers="FOURNISSEUR").first()
        direction = chef.profile.direction
        rh = Direction.objects.filter(nom__icontains="Ressources").first() or Direction.objects.exclude(pk=direction.pk).first()

        def art(nom, code, unite, prix, seuil, mini=0, reappro=0, **kw):
            return st.creer_article(designation=nom, categorie=cat[code], unite=unite, prix_reference=Decimal(prix), seuil_reappro=Decimal(seuil), stock_minimum=Decimal(mini),
                                    quantite_reappro=Decimal(reappro), fournisseur_habituel=fourn, **kw)

        papier = art("Ramette de papier A4 80 g", "FOURN", "Ramette", 3200, 40, 15, 200)
        stylo = art("Stylos à bille (boîte de 50)", "FOURN", "Boîte", 4500, 6, 2, 20)
        toner = art("Cartouche de toner noir", "FOURN", "Unité", 38000, 4, 1, 10)
        gants = art("Gants nitrile (boîte de 100)", "CONSO", "Boîte", 9500, 10, 4, 30)
        acide = art("Acide nitrique 65 %", "CHIM", "Litre", 28000, 6, 2, 12, fiche_securite="FDS-HNO3-2024")
        etalon = art("Solution étalon pH 7", "REACT", "Flacon", 6500, 8, 3, 20)
        eprouv = art("Tubes à essai (carton de 200)", "CONSO", "Carton", 22000, 3, 1, 6)

        def entree(m, ligne, jours=0, fournisseur=fourn, valide_par=None):
            bon = st.creer_bon_entree(mag, m, ligne, today - timedelta(days=jours), "ACHAT", fournisseur, f"BL-{abs(hash(str(ligne))) % 9000 + 1000}")
            st.valider_bon_entree(bon, valide_par or resp)
            return bon

        entree(central, [{"article": papier, "quantite": 300, "cout_unitaire": 3100}, {"article": stylo, "quantite": 12, "cout_unitaire": 4400}, {"article": toner, "quantite": 6, "cout_unitaire": 37000}], 60)
        entree(central, [{"article": papier, "quantite": 100, "cout_unitaire": 3350}], 20)
        entree(labo, [{"article": gants, "quantite": 40, "cout_unitaire": 9300}, {"article": eprouv, "quantite": 5, "cout_unitaire": 21500},
                      {"article": acide, "quantite": 10, "cout_unitaire": 27500, "numero_lot": "HNO3-2406", "date_peremption": today + timedelta(days=25)},
                      {"article": acide, "quantite": 8, "cout_unitaire": 28500, "numero_lot": "HNO3-2511", "date_peremption": today + timedelta(days=400)},
                      {"article": etalon, "quantite": 12, "cout_unitaire": 6400, "numero_lot": "PH7-A1", "date_peremption": today - timedelta(days=4)},
                      {"article": etalon, "quantite": 14, "cout_unitaire": 6500, "numero_lot": "PH7-B2", "date_peremption": today + timedelta(days=200)}], 45)

        def sortie(m, d, ligne, jours):
            b = st.creer_bon_sortie(mag, m, ligne, today - timedelta(days=jours), "CONSOMMATION", d, None, "Service demandeur")
            st.valider_bon_sortie(b, mag)

        sortie(central, direction, [{"article": papier, "quantite": 120}, {"article": stylo, "quantite": 4}], 35)
        sortie(central, rh, [{"article": papier, "quantite": 180}, {"article": toner, "quantite": 3}], 22)
        sortie(central, direction, [{"article": papier, "quantite": 45}], 8)
        sortie(labo, direction, [{"article": gants, "quantite": 18}, {"article": etalon, "quantite": 6}, {"article": acide, "quantite": 4}], 12)
        sortie(labo, direction, [{"article": eprouv, "quantite": 3}], 3)

        t = st.creer_transfert(mag, central, labo, [{"article": stylo, "quantite": 2}], today - timedelta(days=2))
        st.expedier_transfert(t, mag)
        d1 = st.creer_demande(chef, central, [{"article": papier, "quantite": 60}, {"article": stylo, "quantite": 2}], "Fournitures du laboratoire - trimestre")
        st.soumettre_demande(d1, chef)
        d2 = st.creer_demande(chef, central, [{"article": toner, "quantite": 4}], "Réassort de toner", type_demande="ACHAT", urgence=True)
        st.soumettre_demande(d2, chef)
        d3 = st.creer_demande(agent, labo, [{"article": gants, "quantite": 5}], "Gants pour la paillasse 3")
        st.soumettre_demande(d3, agent)
        st.decider_demande(d3, mag, "VALIDEE")
        inv = st.ouvrir_inventaire(mag, central, f"Inventaire du magasin central {today.year}")
        for l in inv.lignes.all()[:2]:
            st.compter(l, mag, l.quantite_theorique - (1 if l.article == stylo else 0))
        self.stdout.write(f"Stocks : {ArticleStock.objects.count()} articles, 2 magasins, entrées, sorties par service, 1 transfert à recevoir, 3 demandes, 1 inventaire en cours.")


    def _personnel(self, users):
        """Agents, paies mensuelles importées (validées et imputées), effectifs budgétaires, une avance et une prévision retenue (Lot 10)."""
        from decimal import Decimal

        from django.core.files.uploadedfile import SimpleUploadedFile

        from budget.models import LigneBudgetaire
        from comptabilite_ecritures.models import CompteComptable
        from core.models import Direction
        from payroll import services as pa
        from payroll.models import AgentPaie, EffectifBudgetaire, PeriodePaie
        from referentiels.models import ExerciceBudgetaire
        from workflow import engine

        if PeriodePaie.objects.exists():
            return
        daaf, resp = users["daaf.demo"], users["resp.financier.demo"]
        ex = ExerciceBudgetaire.objects.filter(est_courant=True).first()
        pa.seed_rubriques()
        today = date.today()
        dirs = [users["chef.labo.demo"].profile.direction, users["daaf.demo"].profile.direction, users["agent.comptable.demo"].profile.direction]
        c661 = CompteComptable.objects.filter(numero="661").first()
        for i, d in enumerate(dirs[:2]):
            if not LigneBudgetaire.objects.filter(exercice=ex, direction=d, compte=c661).exists():
                l = LigneBudgetaire.objects.create(exercice=ex, libelle=f"Rémunérations du personnel - {d.nom}"[:255], direction=d, compte=c661, code=f"PERS-{i + 1:02d}")
                from budget.models import Dotation
                from budget.services import version_active

                va = version_active(ex)
                if va:
                    Dotation.objects.create(version=va, ligne=l, montant=Decimal(48000000 if i == 0 else 16500000))
        # Agents fictifs de démonstration (matricules DEMO-), aucune donnée réelle
        agents = [("DEMO-001", "Agent démo Ingénieur 1", 0, "Ingénieur", 650000), ("DEMO-002", "Agent démo Ingénieur 2", 0, "Ingénieur", 620000), ("DEMO-003", "Agent démo Technicien 1", 0, "Technicien", 380000),
                  ("DEMO-004", "Agent démo Technicien 2", 0, "Technicien", 360000), ("DEMO-005", "Agent démo Technicien 3", 0, "Technicien", 350000), ("DEMO-006", "Agent démo Comptable", 1, "Comptable", 450000),
                  ("DEMO-007", "Agent démo Assistant", 1, "Assistant", 280000), ("DEMO-008", "Agent démo Chauffeur", 1, "Chauffeur", 210000), ("DEMO-009", "Agent démo Caissier", 2, "Caissier", 320000)]
        dernier = today.month - 1 if today.year == ex.date_debut.year else 12
        for mois in range(1, max(dernier, 1) + 1):
            lignes = ["matricule;nom;direction;emploi;SB;IND_LOG;IND_TRANSP;PRIME_REND;HS;CH_PAT;RET_SAL;RET_AVANCE"]
            for k, (mat, nom_, di, emploi, sb) in enumerate(agents):
                prime = sb * 10 // 100 if mois in (6, 12) else 0
                hs = 25000 * ((mois + k) % 3) if emploi in ("Technicien", "Chauffeur") else 0
                brut = sb + sb * 20 // 100 + 25000 + prime + hs
                avance = 50000 if mat == "DEMO-004" and mois >= max(dernier - 1, 1) else 0
                lignes.append(f"{mat};{nom_};{dirs[di].nom};{emploi};{sb};{sb * 20 // 100};25000;{prime};{hs};{brut * 168 // 1000};{brut * 12 // 100};{avance}")
            p = pa.importer_paie(resp, ex, mois, SimpleUploadedFile(f"paie-{mois:02d}.csv", "\n".join(lignes).encode("utf-8")))
            if mois < dernier:
                pa.valider_periode(p, daaf)
                pa.imputer_budget(p, daaf)
        for d, emploi, n, cout in ((dirs[0], "Ingénieur", 3, 950000), (dirs[0], "Technicien", 3, 560000), (dirs[1], "Comptable", 1, 640000), (dirs[1], "Assistant", 1, 400000),
                                   (dirs[1], "Chauffeur", 1, 300000)):
            EffectifBudgetaire.objects.get_or_create(exercice=ex, direction=d, emploi=emploi, defaults={"effectif": n, "cout_mensuel_moyen": Decimal(cout)})
        av = pa.demander_avance(resp, AgentPaie.objects.get(matricule="DEMO-004"), 150000, "Frais de scolarité", 3)
        engine.decider(av.instance_validation, daaf, "APPROUVE")
        pa.demander_avance(resp, AgentPaie.objects.get(matricule="DEMO-007"), 80000, "Frais médicaux", 2)
        s = pa.enregistrer_simulation(resp, ex, f"Prévision {ex.code} - reconduction", {"augmentation_pct": 0, "mois_augmentation": 1})
        pa.retenir_simulation(s, daaf)
        pa.enregistrer_simulation(resp, ex, f"Prévision {ex.code} - recrutement de 2 ingénieurs", {"recrutements": [{"direction": dirs[0].pk, "nombre": 2, "cout_mensuel": 950000, "mois_debut": 10}]})
        self.stdout.write(f"Personnel : {len(agents)} agents fictifs (DEMO-), {max(dernier, 1)} paie(s) importée(s), effectifs budgétaires, 2 avances et 2 scénarios.")


    def _analytique(self, users):
        """Centres de coûts (dont 2 laboratoires), clés de répartition, un projet financé avec convention, tranches, budget et dépenses affectées, fiches de coût (Lot 11)."""
        from datetime import timedelta
        from decimal import Decimal

        from analytique import services as an
        from analytique.models import CentreCout, ComposantCout, Convention, CoutStandard, LigneBudgetProjet, PartenaireFinancier, ProjetFinance, TrancheFinancement
        from expenses.models import DossierDepense
        from inventory.models import ArticleStock
        from referentiels.models import ExerciceBudgetaire
        from revenue.models import Prestation

        if ProjetFinance.objects.exists():
            return
        resp, chef = users["resp.financier.demo"], users["chef.labo.demo"]
        ex = ExerciceBudgetaire.objects.filter(est_courant=True).first()
        today = date.today()
        an.seed_centres()
        dlabo = chef.profile.direction
        c_labo = CentreCout.objects.filter(direction=dlabo, centre_defaut=True).first()
        chimie = CentreCout.objects.get_or_create(code="LAB-CHIMIE", defaults={"libelle": "Laboratoire de chimie", "type_centre": "LABORATOIRE", "direction": dlabo})[0]
        metro = CentreCout.objects.get_or_create(code="LAB-METRO", defaults={"libelle": "Laboratoire de métrologie", "type_centre": "LABORATOIRE", "direction": dlabo})[0]
        principaux = [c for c in (chimie, metro, c_labo) if c]
        for sup in CentreCout.objects.filter(principal=False, actif=True):
            parts = [Decimal("45"), Decimal("35"), Decimal("20")][:len(principaux)]
            parts[-1] += Decimal("100") - sum(parts)
            an.definir_cles(sup, [{"centre_cible": c, "pourcentage": p, "base": "Effectifs (hypothèse de démonstration)"} for c, p in zip(principaux, parts)])

        bailleur = PartenaireFinancier.objects.create(nom="Fonds de démonstration pour la qualité", sigle="FDQ", type_partenaire="BAILLEUR", pays="Côte d'Ivoire")
        PartenaireFinancier.objects.create(nom="Ministère de tutelle (démo)", type_partenaire="ETAT", pays="Côte d'Ivoire")
        p = an.creer_projet(resp, intitule="Accréditation ISO 17025 du laboratoire de chimie", direction=dlabo, responsable=chef, date_debut=today - timedelta(days=240),
                            date_fin=today + timedelta(days=300), statut="EN_COURS", description="Projet de démonstration")
        conv = Convention.objects.create(projet=p, partenaire=bailleur, reference="FDQ-2026-07", objet="Appui à l'accréditation", date_signature=today - timedelta(days=240),
                                         date_fin=today + timedelta(days=45), montant=Decimal("45000000"), taux_frais_gestion=Decimal("7"), conditions="Tranche 2 sur rapport financier de la tranche 1")
        t1 = TrancheFinancement.objects.create(convention=conv, numero=1, montant_prevu=Decimal("20000000"), date_prevue=today - timedelta(days=200))
        an.recevoir_tranche(t1, Decimal("20000000"), today - timedelta(days=195), "VIR-FDQ-0001")
        t2 = TrancheFinancement.objects.create(convention=conv, numero=2, montant_prevu=Decimal("15000000"), date_prevue=today - timedelta(days=10), condition="Rapport financier tranche 1")
        an.appeler_tranche(t2, today - timedelta(days=20))
        TrancheFinancement.objects.create(convention=conv, numero=3, montant_prevu=Decimal("10000000"), date_prevue=today + timedelta(days=120))
        l_eq = LigneBudgetProjet.objects.create(projet=p, categorie="EQUIPEMENT", libelle="Équipements de mesure", montant_prevu=Decimal("22000000"), convention=conv)
        l_fo = LigneBudgetProjet.objects.create(projet=p, categorie="FORMATION", libelle="Formation des analystes", montant_prevu=Decimal("8000000"), convention=conv)
        LigneBudgetProjet.objects.create(projet=p, categorie="PRESTATIONS", libelle="Audit d'accréditation", montant_prevu=Decimal("12000000"), convention=conv)
        LigneBudgetProjet.objects.create(projet=p, categorie="FRAIS_GESTION", libelle="Frais de gestion (7 %)", montant_prevu=Decimal("3000000"), convention=conv)
        dossiers = list(DossierDepense.objects.filter(exercice=ex, statut__in=an.DEPENSES_ENGAGEES, direction=dlabo).order_by("id")[:3])
        for i, d in enumerate(dossiers):
            if i == 0:
                an.affecter_depense(resp, d, [{"projet": p, "ligne_projet": l_eq, "pourcentage": Decimal("100")}])
            elif i == 1:
                an.affecter_depense(resp, d, [{"projet": p, "ligne_projet": l_fo, "pourcentage": Decimal("60")}, {"centre": chimie, "pourcentage": Decimal("40")}])
            else:
                an.affecter_depense(resp, d, [{"centre": metro, "pourcentage": Decimal("100")}])

        art = ArticleStock.objects.filter(designation__icontains="Acide").first()
        for k, prest in enumerate(Prestation.objects.filter(actif=True).order_by("id")[:3]):
            cs = CoutStandard.objects.create(prestation=prest, exercice=ex, centre=chimie if k != 1 else metro, taux_frais_generaux=Decimal("15"), mis_a_jour_par=resp,
                                             commentaire="Fiche de démonstration : temps et quantités à confirmer avec le laboratoire")
            ComposantCout.objects.create(cout=cs, type_composant="MAIN_OEUVRE", libelle="Technicien de laboratoire", quantite=Decimal(2 + k), cout_unitaire=Decimal("4500"))
            if art:
                ComposantCout.objects.create(cout=cs, type_composant="CONSOMMABLE", libelle=art.designation, quantite=Decimal("0.2"), article=art)
            ComposantCout.objects.create(cout=cs, type_composant="AUTRE", libelle="Contrôle qualité", quantite=Decimal("1"), cout_unitaire=Decimal("3000"))
        self.stdout.write(f"Analytique : centres de coûts (dont 2 laboratoires) et clés, projet {p.code} avec convention, 3 tranches, budget, {len(dossiers)} dépense(s) affectée(s), fiches de coût.")


    def _pilotage(self, users):
        """Audit avec recommandations à différents stades, contrôles internes exécutés et un rapport mensuel (Lot 12)."""
        from datetime import timedelta

        from pilotage import services as pi
        from pilotage.models import Audit, PointControle

        if Audit.objects.exists():
            return
        daaf, resp, chef, acdir = users["daaf.demo"], users["resp.financier.demo"], users["chef.labo.demo"], users["agent.comptable.demo"]
        today = date.today()
        pi.seed_points()
        a = pi.creer_audit(daaf, titre="Audit interne de la chaîne de la dépense", type_audit="INTERNE", auditeur="Contrôle interne (démo)", date_debut=today - timedelta(days=90),
                           date_fin=today - timedelta(days=60), statut="RAPPORT_DEFINITIF", synthese="Procédures globalement respectées ; trois axes d'amélioration (démonstration).")
        r1 = pi.creer_recommandation(daaf, a, libelle="Joindre systématiquement la facture avant la liquidation", criticite="HAUTE", direction=chef.profile.direction, responsable=chef,
                                     echeance=today - timedelta(days=10))
        pi.suivre(r1, chef, 40, "Note de service diffusée aux gestionnaires")
        r2 = pi.creer_recommandation(daaf, a, libelle="Formaliser la mise en concurrence pour les achats au-delà du seuil", criticite="MOYENNE", direction=resp.profile.direction, responsable=resp,
                                     echeance=today + timedelta(days=45))
        pi.suivre(r2, resp, 100, "Procédure d'achat mise à jour et validée")
        r3 = pi.creer_recommandation(daaf, a, libelle="Arrêter la caisse chaque semaine", criticite="FAIBLE", responsable=acdir, echeance=today - timedelta(days=30))
        pi.suivre(r3, acdir, 100, "Arrêtés hebdomadaires en place")
        pi.verifier(r3, daaf)
        pi.creer_audit(daaf, titre="Mission de la Cour des comptes - exercice précédent", type_audit="COUR_COMPTES", auditeur="Cour des comptes", date_debut=today + timedelta(days=20), statut="PLANIFIE")
        for code in ("CI-DEP-01", "CI-DEP-02", "CI-BUD-01", "CI-PAI-01"):
            pi.executer_automatique(resp, PointControle.objects.get(code=code))
        pi.executer_controle(resp, PointControle.objects.get(code="CI-TRE-02"), "PARTIEL", today.strftime("%m/%Y"), "Rapprochement du compte principal en cours ; écarts non justifiés",
                             creer_reco=True, responsable=acdir, echeance=today + timedelta(days=15))
        pi.generer_rapport(resp, "MENSUEL", reference=today.replace(day=1) - timedelta(days=1))
        self.stdout.write("Pilotage : 2 audits, 4 recommandations, 5 contrôles internes exécutés, 1 rapport mensuel.")
