from datetime import date, timedelta

from django.core.management import call_command
from django.test import TestCase
from rest_framework.test import APIClient

from daaf_finance.models import Budget, Depense, Recette
from workflow import engine
from workflow.models import CircuitValidation
from workflow.tests import creer
from core.models import Direction

from . import pilotage


class PilotageTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        call_command("setup_daaf_lot1", "--sans-tiers", verbosity=0)
        cls.daaf = Direction.objects.get(nom="Direction Administrative et Financière - DAAF")
        cls.directeur = creer("daafdir", "DIRECTEUR", cls.daaf)
        cls.agent = creer("ag", "AGENT", cls.daaf)

    def test_dashboard_vide_ne_plante_pas(self):
        c = APIClient()
        c.force_authenticate(self.directeur)
        r = c.get("/api/daaf/dashboard/")
        self.assertEqual(r.status_code, 200, r.content)
        p = r.data["pilotage"]
        self.assertEqual(len(p["tendances"]["labels"]), 12)
        self.assertEqual(p["validations"]["en_attente"], 0)
        self.assertEqual(p["exercice"]["statut"], "OUVERT")

    def test_tendances_repartition_et_creances(self):
        today = date.today()
        Depense.objects.create(categorie="CARBURANT", montant=1000, date_engagement=today, fournisseur_nom="Total CI")
        Depense.objects.create(categorie="CARBURANT", montant=500, date_engagement=today, fournisseur_nom="Total CI")
        Recette.objects.create(montant=3000, date_emission=today - timedelta(days=100), statut="EMISE")
        Recette.objects.create(montant=200, date_emission=today, date_encaissement=today, statut="ENCAISSEE")
        t = pilotage.tendances_financieres()
        self.assertEqual(t["depenses"][-1], 1500.0)
        self.assertEqual(t["recettes_encaissees"][-1], 200.0)
        self.assertEqual(t["solde_cumule"][-1], -1300.0)
        self.assertEqual(pilotage.top_fournisseurs()[0], {"fournisseur": "Total CI", "montant": 1500.0, "nombre": 2})
        cre = {c["tranche"]: c["montant"] for c in pilotage.creances_par_anciennete()}
        self.assertEqual(cre["> 90 j"], 3000.0)
        self.assertEqual(cre["0-30 j"], 0.0)  # la recette encaissée n'est pas une créance

    def test_validations_et_alertes(self):
        circuit = CircuitValidation.objects.get(code="DEPENSE")
        inst = engine.demarrer(circuit, objet_type="x", montant=5000, demandeur=self.agent)
        inst.created_at = inst.created_at - timedelta(days=5)
        inst.save(update_fields=["created_at"])
        v = pilotage.validations()
        self.assertEqual(v["en_attente"], 1)
        self.assertEqual(v["en_retard"], 1)
        self.assertEqual(v["plus_ancienne_jours"], 5)
        al = pilotage.alertes(v, pilotage.delegations(), pilotage.exercice_courant(), pilotage.creances_par_anciennete())
        self.assertEqual(al[0]["niveau"], "critique")
        engine.decider(inst, self.directeur, "APPROUVE")
        v = pilotage.validations()
        self.assertEqual(v["en_attente"], 0)
        self.assertEqual(v["approuvees_30j"], 1)
        self.assertIsNotNone(v["delai_moyen_heures"])

    def test_budget_par_direction(self):
        Budget.objects.create(direction=self.daaf, annee="2026", montant_prevu=1000, montant_engage=400)
        b = pilotage.budget_par_direction()
        self.assertEqual(b[0]["taux_engagement"], 40.0)
