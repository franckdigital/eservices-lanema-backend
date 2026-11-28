from django.contrib.auth.models import User
from django.core.management import call_command
from django.core.management.base import CommandError
from django.test import TestCase, override_settings
from rest_framework.test import APIClient

from workflow import engine
from workflow.models import InstanceValidation


class SeedFinanceDemoTests(TestCase):
    def lancer(self, *args):
        call_command("seed_finance_demo", "--force", *args, verbosity=0)

    @override_settings(DEBUG=False)
    def test_refuse_en_production_sans_force(self):
        with self.assertRaises(CommandError):
            call_command("seed_finance_demo", verbosity=0)
        self.assertFalse(User.objects.filter(username="daaf.demo").exists())

    @override_settings(DEBUG=True)
    def test_autorise_en_debug(self):
        call_command("seed_finance_demo", "--sans-donnees", verbosity=0)
        self.assertTrue(User.objects.filter(username="daaf.demo").exists())

    def test_roles_et_idempotence(self):
        self.lancer()
        n_users, n_inst = User.objects.count(), InstanceValidation.objects.count()
        self.lancer()
        self.assertEqual(User.objects.count(), n_users)
        self.assertEqual(InstanceValidation.objects.count(), n_inst)
        u = lambda n: User.objects.get(username=n)
        self.assertTrue(engine.est_qualifie(u("daaf.demo"), "DAAF"))
        self.assertTrue(engine.est_qualifie(u("resp.financier.demo"), "RESP_FINANCIER"))
        self.assertTrue(engine.est_qualifie(u("agent.comptable.demo"), "AGENT_COMPTABLE"))
        self.assertTrue(engine.est_qualifie(u("dg.demo"), "DG"))
        self.assertFalse(engine.est_qualifie(u("agent.financier.demo"), "RESP_FINANCIER"))
        self.assertFalse(engine.est_qualifie(u("demandeur.demo"), "DAAF"))

    def test_droits_par_role(self):
        self.lancer()
        c = APIClient()
        circuits = "/api/finance/workflow/circuits/"
        ecriture = {"code": "TEST", "libelle": "Test"}
        for username, lecture, ecrit in (
            ("daaf.demo", 200, 201), ("resp.financier.demo", 200, 403), ("agent.financier.demo", 200, 403),
            ("agent.comptable.demo", 200, 403), ("agent.ac.demo", 200, 403), ("demandeur.demo", 403, 403), ("dg.demo", 200, 201),
        ):
            c.force_authenticate(User.objects.get(username=username))
            self.assertEqual(c.get(circuits).status_code, lecture, username)
            r = c.post(circuits, {**ecriture, "code": f"T-{username}"}, format="json")
            self.assertEqual(r.status_code, ecrit, (username, r.content))
        # le responsable financier voit les demandes déléguées et peut valider
        c.force_authenticate(User.objects.get(username="resp.financier.demo"))
        self.assertGreaterEqual(len(c.get("/api/finance/workflow/instances/a-valider/").data), 1)
        # le demandeur ne voit que ses propres demandes, jamais celles des autres
        c.force_authenticate(User.objects.get(username="demandeur.demo"))
        self.assertEqual(len(c.get("/api/finance/workflow/instances/a-valider/").data), 0)
