from datetime import date
from decimal import Decimal

from django.core.management import call_command
from django.test import TestCase
from rest_framework.test import APIClient

from core.models import Direction
from daaf_finance.models import Budget
from referentiels.models import ExerciceBudgetaire
from workflow import engine
from workflow.tests import creer

from . import services
from .models import BudgetVersion, Dotation, LigneBudgetaire, VirementCredit

API = "/api/finance/budget/"


class BudgetBase(TestCase):
    @classmethod
    def setUpTestData(cls):
        call_command("setup_daaf_lot1", "--sans-tiers", verbosity=0)
        cls.daaf_dir = Direction.objects.get(nom="Direction Administrative et Financière - DAAF")
        cls.sf = Direction.objects.get(nom="DAAF — Service financier")
        cls.ac = Direction.objects.get(nom="Agence comptable")
        cls.tech = Direction.objects.create(nom="Direction technique test")
        cls.dg_dir = Direction.objects.create(nom="Direction Générale test", type_direction="direction_generale")
        cls.daaf = creer("daaf", "DIRECTEUR", cls.daaf_dir)
        cls.resp = creer("resp", "CHEF_SERVICE", cls.sf)
        cls.agent_sf = creer("agentsf", "AGENT", cls.sf)
        cls.ac_dir = creer("acdir", "DIRECTEUR", cls.ac)
        cls.dg = creer("dg", "DIRECTEUR", None, direction_generale=cls.dg_dir)
        cls.chef_tech = creer("chef", "DIRECTEUR", cls.tech)
        cls.agent_tech = creer("agtech", "AGENT", cls.tech)
        cls.ex = ExerciceBudgetaire.objects.get(est_courant=True)

    def setUp(self):
        self.c = APIClient()

    def as_(self, user):
        self.c.force_authenticate(user)
        return self.c

    def budget_valide(self, montant_a="10000000", montant_b="4000000"):
        """Crée deux lignes et un budget initial validé (DAAF puis DG)."""
        self.l1 = LigneBudgetaire.objects.create(exercice=self.ex, libelle="Fournitures", direction=self.tech)
        self.l2 = LigneBudgetaire.objects.create(exercice=self.ex, libelle="Missions", direction=self.tech)
        v = services.creer_version(self.ex, "INITIAL", self.daaf)
        Dotation.objects.create(version=v, ligne=self.l1, montant=Decimal(montant_a))
        Dotation.objects.create(version=v, ligne=self.l2, montant=Decimal(montant_b))
        services.soumettre_version(v, self.resp)
        engine.decider(v.instance_validation, self.daaf, "APPROUVE")
        engine.decider(v.instance_validation, self.dg, "APPROUVE")
        v.refresh_from_db()
        return v


class PreparationTests(BudgetBase):
    def test_propositions_arbitrage_consolidation_validation(self):
        # un responsable de direction soumet ses besoins ; il ne peut pas le faire pour une autre direction
        c = self.as_(self.chef_tech)
        r = c.post(API + "propositions/", {"exercice": self.ex.pk, "direction": self.tech.pk, "libelle": "Réactifs", "nature": "FONCTIONNEMENT", "montant_demande": "6000000"}, format="json")
        self.assertEqual(r.status_code, 201, r.content)
        pid = r.data["id"]
        r = c.post(API + "propositions/", {"exercice": self.ex.pk, "direction": self.daaf_dir.pk, "libelle": "X", "montant_demande": "100"}, format="json")
        self.assertEqual(r.status_code, 403)
        self.assertEqual(c.post(f"{API}propositions/{pid}/arbitrer/", {"decision": "RETENUE"}, format="json").status_code, 403)
        # un simple agent technique ne soumet pas
        self.assertEqual(self.as_(self.agent_tech).get(API + "propositions/").status_code, 403)
        c = self.as_(self.daaf)
        c.post(API + "propositions/", {"exercice": self.ex.pk, "direction": self.tech.pk, "libelle": "Maintenance", "nature": "INVESTISSEMENT", "montant_demande": "9000000"}, format="json")
        ids = [p["id"] for p in c.get(API + "propositions/").data]
        r = c.post(f"{API}propositions/{pid}/arbitrer/", {"decision": "AJUSTEE", "montant_arbitre": "5000000", "commentaire": "Réduit"}, format="json")
        self.assertEqual(r.status_code, 200, r.content)
        autre = [i for i in ids if i != pid][0]
        self.assertEqual(c.post(f"{API}propositions/{autre}/arbitrer/", {"decision": "REJETEE"}, format="json").status_code, 400)  # motif requis
        c.post(f"{API}propositions/{autre}/arbitrer/", {"decision": "REJETEE", "commentaire": "Hors enveloppe"}, format="json")
        # consolidation par le Service financier : seule la proposition retenue devient une ligne avec le montant arbitré
        c = self.as_(self.resp)
        r = c.post(API + "propositions/consolider/", {}, format="json")
        self.assertEqual(r.status_code, 200, r.content)
        self.assertEqual(r.data["propositions_integrees"], 1)
        d = Dotation.objects.get()
        self.assertEqual(d.montant, Decimal("5000000"))
        # soumission : DAAF puis DG
        v = BudgetVersion.objects.get()
        self.assertEqual(c.post(f"{API}versions/{v.pk}/soumettre/").status_code, 200)
        v.refresh_from_db()
        self.assertEqual(v.statut, "EN_VALIDATION")
        inst = v.instance_validation
        engine.decider(inst, self.daaf, "APPROUVE")
        v.refresh_from_db()
        self.assertEqual(v.statut, "EN_VALIDATION")  # le DG doit encore valider
        with self.assertRaises(engine.ValidationError):
            engine.decider(inst, self.resp, "APPROUVE")  # ni délégué ni DG
        engine.decider(inst, self.dg, "APPROUVE")
        v.refresh_from_db()
        self.assertEqual(v.statut, "VALIDE")
        b = Budget.objects.get(direction=self.tech, annee=self.ex.code, categorie="FONCTIONNEMENT")
        self.assertEqual(b.montant_prevu, Decimal("5000000"))  # synchronisé avec les KPI DAAF

    def test_rejet_du_budget(self):
        l = LigneBudgetaire.objects.create(exercice=self.ex, libelle="L", direction=self.tech)
        v = services.creer_version(self.ex, "INITIAL", self.daaf)
        Dotation.objects.create(version=v, ligne=l, montant=1000)
        with self.assertRaises(Exception):
            services.soumettre_version(v, self.daaf)  # la DAAF ne soumet pas elle-même
        services.soumettre_version(v, self.resp)
        engine.decider(v.instance_validation, self.daaf, "REJETE", "Revoir les montants")
        v.refresh_from_db()
        self.assertEqual(v.statut, "REJETE")
        self.assertIsNotNone(services.creer_version(self.ex, "INITIAL", self.daaf))  # on peut repartir d'une nouvelle version

    def test_regles_versions(self):
        from rest_framework.exceptions import ValidationError
        with self.assertRaises(ValidationError):
            services.creer_version(self.ex, "RECTIFICATIF", self.daaf, motif="x")  # pas de budget validé
        self.budget_valide()
        with self.assertRaises(ValidationError):
            services.creer_version(self.ex, "INITIAL", self.daaf)  # initial déjà validé
        with self.assertRaises(ValidationError):
            services.creer_version(self.ex, "RECTIFICATIF", self.daaf)  # motif obligatoire
        r = services.creer_version(self.ex, "RECTIFICATIF", self.daaf, motif="Ajustement")
        self.assertEqual(r.dotations.count(), 2)
        with self.assertRaises(ValidationError):
            services.creer_version(self.ex, "RECTIFICATIF", self.daaf, motif="bis")  # une seule version en cours


class ExecutionTests(BudgetBase):
    def mvt(self, ligne, typ, montant, d=None):
        return self.c.post(API + "mouvements/", {"ligne": ligne.pk, "type_mouvement": typ, "montant": str(montant), "date_mouvement": str(d or date.today())}, format="json")

    def test_chaine_et_credit(self):
        self.budget_valide()
        self.as_(self.resp)
        self.assertEqual(self.mvt(self.l1, "ENGAGEMENT", 11000000).status_code, 400)  # > crédit
        self.assertEqual(self.mvt(self.l1, "ENGAGEMENT", 6000000).status_code, 201)
        self.assertEqual(self.mvt(self.l1, "ENGAGEMENT", 5000000).status_code, 400)  # dépasse le disponible (4 M)
        self.assertEqual(self.mvt(self.l1, "LIQUIDATION", 7000000).status_code, 400)  # > engagé
        self.assertEqual(self.mvt(self.l1, "LIQUIDATION", 4000000).status_code, 201)
        self.assertEqual(self.mvt(self.l1, "ORDONNANCEMENT", 5000000).status_code, 400)  # > liquidé
        self.assertEqual(self.mvt(self.l1, "ORDONNANCEMENT", 4000000).status_code, 201)
        # le paiement est communiqué par l'Agence comptable
        self.as_(self.ac_dir)
        self.assertEqual(self.mvt(self.l1, "ENGAGEMENT", 1).status_code, 403)
        self.assertEqual(self.mvt(self.l1, "PAIEMENT", 5000000).status_code, 400)  # > ordonnancé
        self.assertEqual(self.mvt(self.l1, "PAIEMENT", 3000000).status_code, 201)
        s = services.situation_ligne(self.l1)
        self.assertEqual((s["credit_actuel"], s["engage"], s["liquide"], s["ordonnance"], s["paye"], s["disponible"]),
                         (Decimal("10000000"), Decimal("6000000"), Decimal("4000000"), Decimal("4000000"), Decimal("3000000"), Decimal("4000000")))
        self.assertEqual(s["taux_engagement"], 60.0)
        self.assertEqual(Budget.objects.get(direction=self.tech, annee=self.ex.code).montant_realise, Decimal("3000000"))
        # un agent du service financier (palier terrain) ne peut rien saisir
        self.as_(self.agent_sf)
        self.assertEqual(self.mvt(self.l1, "ENGAGEMENT", 1).status_code, 403)

    def test_suppression_coherente(self):
        self.budget_valide()
        self.as_(self.resp)
        eng = self.mvt(self.l1, "ENGAGEMENT", 5000000).data["id"]
        self.mvt(self.l1, "LIQUIDATION", 2000000)
        # supprimer l'engagement laisserait une liquidation sans engagement : refusé, et rien n'est perdu
        r = self.c.delete(f"{API}mouvements/{eng}/")
        self.assertEqual(r.status_code, 400)
        self.assertEqual(services.situation_ligne(self.l1)["engage"], Decimal("5000000"))

    def test_exercice_clos_refuse(self):
        self.budget_valide()
        self.ex.statut = "CLOS"
        self.ex.save()
        self.as_(self.resp)
        self.assertEqual(self.mvt(self.l1, "ENGAGEMENT", 1000).status_code, 400)


class VirementTests(BudgetBase):
    def test_virement_valide_et_applique(self):
        self.budget_valide()
        c = self.as_(self.resp)
        base = {"exercice": self.ex.pk, "ligne_source": self.l1.pk, "ligne_cible": self.l2.pk, "motif": "Besoin de missions"}
        self.assertEqual(c.post(API + "virements/", {**base, "montant": "11000000"}, format="json").status_code, 400)  # source insuffisante
        self.assertEqual(c.post(API + "virements/", {**base, "ligne_cible": self.l1.pk, "montant": "1"}, format="json").status_code, 400)
        r = c.post(API + "virements/", {**base, "montant": "3000000"}, format="json")
        self.assertEqual(r.status_code, 201, r.content)
        self.assertEqual(r.data["statut"], "EN_VALIDATION")
        # le crédit n'a pas bougé tant que la DAAF n'a pas validé
        self.assertEqual(services.situation_ligne(self.l2)["credit_actuel"], Decimal("4000000"))
        # les virements en attente réduisent le disponible demandable
        self.assertEqual(c.post(API + "virements/", {**base, "montant": "8000000"}, format="json").status_code, 400)
        vir = VirementCredit.objects.get()
        engine.decider(vir.instance_validation, self.daaf, "APPROUVE")
        vir.refresh_from_db()
        self.assertEqual(vir.statut, "APPLIQUE")
        self.assertEqual(services.situation_ligne(self.l1)["credit_actuel"], Decimal("7000000"))
        self.assertEqual(services.situation_ligne(self.l2)["credit_actuel"], Decimal("7000000"))

    def test_virement_rejete_ne_change_rien(self):
        self.budget_valide()
        v = services.demander_virement(self.ex, self.l1, self.l2, Decimal("1000000"), "m", self.resp)
        engine.decider(v.instance_validation, self.daaf, "REJETE", "Non")
        v.refresh_from_db()
        self.assertEqual(v.statut, "REJETE")
        self.assertEqual(services.situation_ligne(self.l2)["credit_actuel"], Decimal("4000000"))

    def test_rectificatif_reprend_les_virements(self):
        self.budget_valide()
        v = services.demander_virement(self.ex, self.l1, self.l2, Decimal("2000000"), "m", self.resp)
        engine.decider(v.instance_validation, self.daaf, "APPROUVE")
        rect = services.creer_version(self.ex, "RECTIFICATIF", self.daaf, motif="Collectif budgétaire")
        montants = {d.ligne_id: d.montant for d in rect.dotations.all()}
        self.assertEqual(montants[self.l1.pk], Decimal("8000000"))
        self.assertEqual(montants[self.l2.pk], Decimal("6000000"))


class SituationEtExportTests(BudgetBase):
    def test_situation_dashboard_exports(self):
        self.budget_valide()
        c = self.as_(self.resp)
        c.post(API + "mouvements/", {"ligne": self.l1.pk, "type_mouvement": "ENGAGEMENT", "montant": "9000000", "date_mouvement": str(date.today())}, format="json")
        r = c.get(API + "situation/")
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.data["totaux"]["credit_actuel"], Decimal("14000000"))
        self.assertEqual(r.data["totaux"]["engage"], Decimal("9000000"))
        d = c.get(API + "dashboard/").data
        self.assertEqual(d["lignes_sous_tension"][0]["code"], self.l1.code)  # 90 % engagé
        x = c.get(API + "situation/export/?fmt=xlsx")
        self.assertEqual(x.status_code, 200)
        self.assertIn("spreadsheetml", x["Content-Type"])
        self.assertTrue(x.content.startswith(b"PK"))
        p = c.get(API + "situation/export/?fmt=pdf")
        self.assertEqual(p["Content-Type"], "application/pdf")
        self.assertTrue(p.content.startswith(b"%PDF"))
        # accès réservé au pôle financier
        self.as_(self.agent_tech)
        self.assertEqual(self.c.get(API + "situation/").status_code, 403)
        self.assertEqual(self.c.get(API + "situation/export/").status_code, 403)

    def test_exercices_lisibles_par_un_responsable_de_direction(self):
        self.assertEqual(self.as_(self.chef_tech).get(API + "exercices/").status_code, 200)
        self.assertEqual(self.as_(self.agent_tech).get(API + "exercices/").status_code, 403)

    def test_ecriture_reservee_a_l_encadrement(self):
        c = self.as_(self.agent_sf)
        self.assertEqual(c.get(API + "lignes/").status_code, 200)
        self.assertEqual(c.post(API + "lignes/", {"exercice": self.ex.pk, "libelle": "x", "direction": self.tech.pk}, format="json").status_code, 403)
        c = self.as_(self.resp)
        r = c.post(API + "lignes/", {"exercice": self.ex.pk, "libelle": "Carburant", "direction": self.tech.pk, "nature": "FONCTIONNEMENT"}, format="json")
        self.assertEqual(r.status_code, 201, r.content)
        self.assertTrue(r.data["code"].startswith("LB-"))
