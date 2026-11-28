from datetime import date, timedelta
from decimal import Decimal

from django.contrib.auth.models import User
from django.core.management import call_command
from django.test import TestCase
from rest_framework.test import APIClient

from core.models import Direction, UserProfile
from referentiels.models import ExerciceBudgetaire, Tiers
from workflow import engine
from workflow.models import CircuitValidation, Delegation, JournalOperation


def creer(username, role, direction=None, **kw):
    u = User.objects.create_user(username, password="x", first_name=username.capitalize())
    UserProfile.objects.update_or_create(user=u, defaults=dict(role=role, direction=direction, **kw))
    u.refresh_from_db()
    return u


class Lot1Base(TestCase):
    @classmethod
    def setUpTestData(cls):
        call_command("setup_daaf_lot1", "--sans-tiers", verbosity=0)
        cls.daaf = Direction.objects.get(nom="Direction Administrative et Financière - DAAF")
        cls.sf = Direction.objects.get(nom="DAAF — Service financier")
        cls.ac = Direction.objects.get(nom="Agence comptable")
        cls.technique = Direction.objects.create(nom="Direction technique test")
        cls.directeur_daaf = creer("daaf", "DIRECTEUR", cls.daaf)
        cls.resp_fin = creer("respfin", "CHEF_SERVICE", cls.sf)
        cls.agent_sf = creer("agentsf", "AGENT", cls.sf)
        cls.agent = creer("agent", "AGENT", cls.technique)
        cls.circuit = CircuitValidation.objects.get(code="DEPENSE")


class SeedTests(Lot1Base):
    def test_seed_idempotent(self):
        n = Direction.objects.count()
        call_command("setup_daaf_lot1", "--sans-tiers", verbosity=0)
        self.assertEqual(Direction.objects.count(), n)
        self.assertEqual(CircuitValidation.objects.filter(code="DEPENSE").count(), 1)

    def test_structure_et_referentiels(self):
        self.assertEqual(self.sf.parent_direction, self.daaf)
        from comptabilite_ecritures.models import CompteComptable
        self.assertTrue(CompteComptable.objects.filter(numero="401").exists())
        self.assertTrue(CompteComptable.objects.filter(numero="706").exists())
        self.assertEqual(ExerciceBudgetaire.objects.filter(est_courant=True).count(), 1)

    def test_reprend_la_daaf_existante(self):
        # la direction existe déjà (cas de la production) : aucun doublon
        self.assertEqual(Direction.objects.filter(nom="Direction Administrative et Financière - DAAF").count(), 1)


class CircuitTests(Lot1Base):
    def demarrer(self, montant=1000000):
        return engine.demarrer(self.circuit, objet_type="daaf_finance.Depense", objet_ref="DEP-1", montant=montant, demandeur=self.agent)

    def test_la_daaf_valide_tous_les_montants(self):
        for m in (10, 5_000_000_000):
            inst = self.demarrer(m)
            engine.decider(inst, self.directeur_daaf, "APPROUVE")
            inst.refresh_from_db()
            self.assertEqual(inst.statut, "APPROUVEE")

    def test_non_habilite_refuse(self):
        inst = self.demarrer()
        with self.assertRaises(engine.ValidationError) as cm:
            engine.decider(inst, self.resp_fin, "APPROUVE")  # pas de délégation
        self.assertEqual(cm.exception.status, 403)
        with self.assertRaises(engine.ValidationError):
            engine.decider(inst, self.agent, "APPROUVE")

    def test_demandeur_ne_valide_pas_sa_demande(self):
        inst = engine.demarrer(self.circuit, objet_type="x", montant=1, demandeur=self.directeur_daaf)
        with self.assertRaises(engine.ValidationError):
            engine.decider(inst, self.directeur_daaf, "APPROUVE")

    def test_rejet_exige_commentaire(self):
        inst = self.demarrer()
        with self.assertRaises(engine.ValidationError):
            engine.decider(inst, self.directeur_daaf, "REJETE", "")
        engine.decider(inst, self.directeur_daaf, "REJETE", "Crédit insuffisant")
        inst.refresh_from_db()
        self.assertEqual(inst.statut, "REJETEE")

    def test_delegation_au_responsable_financier(self):
        today = date.today()
        d = Delegation.objects.create(delegant=self.directeur_daaf, delegataire=self.resp_fin, date_debut=today, date_fin=today + timedelta(days=5))
        inst = self.demarrer()
        self.assertIn(inst, engine.a_valider_par(self.resp_fin))
        engine.decider(inst, self.resp_fin, "APPROUVE")
        action = inst.actions.get()
        self.assertEqual(action.au_titre_de, self.directeur_daaf)
        self.assertEqual(action.acteur, self.resp_fin)
        # expirée ou révoquée : plus de droit
        inst2 = self.demarrer()
        d.revoquee = True
        d.save()
        with self.assertRaises(engine.ValidationError):
            engine.decider(inst2, self.resp_fin, "APPROUVE")
        d.revoquee = False
        d.date_debut, d.date_fin = today - timedelta(days=10), today - timedelta(days=1)
        d.save()
        with self.assertRaises(engine.ValidationError):
            engine.decider(inst2, self.resp_fin, "APPROUVE")

    def test_delegation_non_transitive(self):
        today = date.today()
        Delegation.objects.create(delegant=self.directeur_daaf, delegataire=self.resp_fin, date_debut=today, date_fin=today)
        Delegation.objects.create(delegant=self.resp_fin, delegataire=self.agent_sf, date_debut=today, date_fin=today)
        inst = self.demarrer()
        with self.assertRaises(engine.ValidationError):
            engine.decider(inst, self.agent_sf, "APPROUVE")

    def test_seuils_par_tranche(self):
        c = CircuitValidation.objects.create(code="SEUILS", libelle="Seuils")
        c.etapes.create(ordre=1, libelle="Resp. financier", approbateur="RESP_FINANCIER", montant_min=0, montant_max=Decimal("1000000"))
        c.etapes.create(ordre=2, libelle="DAAF", approbateur="DAAF", montant_min=Decimal("1000000.01"))
        petit = engine.demarrer(c, objet_type="x", montant=500, demandeur=self.agent)
        gros = engine.demarrer(c, objet_type="x", montant=5_000_000, demandeur=self.agent)
        self.assertEqual(engine.etape_courante(petit).approbateur, "RESP_FINANCIER")
        self.assertEqual(engine.etape_courante(gros).approbateur, "DAAF")

    def test_journal_alimente(self):
        inst = self.demarrer()
        engine.decider(inst, self.directeur_daaf, "APPROUVE")
        self.assertTrue(JournalOperation.objects.filter(action="VALIDATE", objet_id=str(inst.pk)).exists())


class ApiTests(Lot1Base):
    def setUp(self):
        self.c = APIClient()

    def test_exercice_clos_refuse_ecriture(self):
        ex = ExerciceBudgetaire.objects.get(est_courant=True)
        self.c.force_authenticate(self.directeur_daaf)
        r = self.c.post(f"/api/finance/referentiels/exercices/{ex.pk}/cloturer/")
        self.assertEqual(r.status_code, 200, r.content)
        r = self.c.post("/api/daaf/finance/depenses/", {"direction": self.technique.pk, "categorie": "FONCTIONNEMENT", "montant": "1000",
                                                        "date_engagement": f"{ex.date_debut.year}-03-01", "statut": "ENGAGEE"}, format="json")
        self.assertEqual(r.status_code, 400, r.content)
        # réouverture : l'écriture repasse
        self.c.post(f"/api/finance/referentiels/exercices/{ex.pk}/ouvrir/")
        r = self.c.post("/api/daaf/finance/depenses/", {"direction": self.technique.pk, "categorie": "FONCTIONNEMENT", "montant": "1000",
                                                        "date_engagement": f"{ex.date_debut.year}-03-01", "statut": "ENGAGEE"}, format="json")
        self.assertEqual(r.status_code, 201, r.content)
        self.assertTrue(JournalOperation.objects.filter(modele="daaf_finance.Depense", action="CREATE").exists())

    def test_exercice_verrouille_definitif(self):
        ex = ExerciceBudgetaire.objects.get(est_courant=True)
        self.c.force_authenticate(self.directeur_daaf)
        self.c.post(f"/api/finance/referentiels/exercices/{ex.pk}/cloturer/")
        self.assertEqual(self.c.post(f"/api/finance/referentiels/exercices/{ex.pk}/verrouiller/").status_code, 200)
        self.assertEqual(self.c.post(f"/api/finance/referentiels/exercices/{ex.pk}/ouvrir/").status_code, 400)

    def test_permissions_referentiels(self):
        self.c.force_authenticate(self.agent)  # direction technique : aucun accès
        self.assertEqual(self.c.get("/api/finance/referentiels/devises/").status_code, 403)
        self.c.force_authenticate(self.agent_sf)  # lecture oui, écriture non
        self.assertEqual(self.c.get("/api/finance/referentiels/devises/").status_code, 200)
        self.assertEqual(self.c.post("/api/finance/referentiels/devises/", {"code": "GBP", "libelle": "Livre"}, format="json").status_code, 403)
        self.c.force_authenticate(self.directeur_daaf)
        self.assertEqual(self.c.post("/api/finance/referentiels/devises/", {"code": "GBP", "libelle": "Livre"}, format="json").status_code, 201)

    def test_tiers_ecriture_service_financier(self):
        self.c.force_authenticate(self.resp_fin)
        r = self.c.post("/api/finance/referentiels/tiers/", {"raison_sociale": "ACME SARL", "type_tiers": "FOURNISSEUR"}, format="json")
        self.assertEqual(r.status_code, 201, r.content)
        self.assertTrue(r.data["code"].startswith("TIE-"))

    def test_synchronisation_tiers_sans_doublon(self):
        from comptabilite_fournisseurs.models import FournisseurComptable
        from daaf_achats.models import Fournisseur
        FournisseurComptable.objects.create(raison_sociale="Papeterie Abidjan", telephone="0102")
        Fournisseur.objects.create(nom="papeterie abidjan", contact="M. Kone")
        Fournisseur.objects.create(nom="Autre Fournisseur")
        self.c.force_authenticate(self.directeur_daaf)
        self.assertEqual(self.c.post("/api/finance/referentiels/tiers/synchroniser/").status_code, 200)
        self.assertEqual(Tiers.objects.count(), 2)
        self.c.post("/api/finance/referentiels/tiers/synchroniser/")
        self.assertEqual(Tiers.objects.count(), 2)
        self.assertEqual(FournisseurComptable.objects.count(), 1)  # anciennes tables conservées
        self.assertEqual(Fournisseur.objects.count(), 2)
        t = Tiers.objects.get(raison_sociale="Papeterie Abidjan")
        self.assertEqual(t.contact_nom, "M. Kone")
        self.assertIsNotNone(t.source_fournisseur_achat)

    def test_api_validation_et_delegation(self):
        self.c.force_authenticate(self.agent)
        r = self.c.post("/api/finance/workflow/instances/", {"circuit": self.circuit.pk, "objet_type": "x", "montant": "5000", "objet_ref": "DEP-9"}, format="json")
        self.assertEqual(r.status_code, 201, r.content)
        iid = r.data["id"]
        # le directeur DAAF délègue au responsable financier
        self.c.force_authenticate(self.directeur_daaf)
        today = date.today()
        r = self.c.post("/api/finance/workflow/delegations/", {"delegataire": self.resp_fin.pk, "date_debut": str(today), "date_fin": str(today + timedelta(days=3))}, format="json")
        self.assertEqual(r.status_code, 201, r.content)
        self.c.force_authenticate(self.resp_fin)
        self.assertEqual(len(self.c.get("/api/finance/workflow/instances/a-valider/").data), 1)
        r = self.c.post(f"/api/finance/workflow/instances/{iid}/approuver/", {}, format="json")
        self.assertEqual(r.status_code, 200, r.content)
        self.assertEqual(r.data["statut"], "APPROUVEE")
        # un agent technique ne peut pas déléguer
        self.c.force_authenticate(self.agent)
        r = self.c.post("/api/finance/workflow/delegations/", {"delegataire": self.agent_sf.pk, "date_debut": str(today), "date_fin": str(today)}, format="json")
        self.assertEqual(r.status_code, 400)

    def test_hierarchie_sans_boucle(self):
        self.c.force_authenticate(self.directeur_daaf)
        url = "/api/finance/workflow/hierarchie/"
        self.assertEqual(self.c.patch(url, {"utilisateur": self.agent.pk, "superieur_direct": self.resp_fin.pk}, format="json").status_code, 200)
        self.assertEqual(self.c.patch(url, {"utilisateur": self.resp_fin.pk, "superieur_direct": self.agent.pk}, format="json").status_code, 400)
        self.agent.refresh_from_db()
        self.assertEqual(engine.superieurs_de(self.agent), [self.resp_fin])
        # un agent ne peut pas modifier la hiérarchie
        self.c.force_authenticate(self.agent)
        self.assertEqual(self.c.patch(url, {"utilisateur": self.agent.pk, "superieur_direct": None}, format="json").status_code, 403)

    def test_journal_accessible_aux_membres(self):
        self.c.force_authenticate(self.agent)
        self.assertEqual(self.c.get("/api/finance/workflow/journal/").status_code, 403)
        self.c.force_authenticate(self.agent_sf)
        self.assertEqual(self.c.get("/api/finance/workflow/journal/").status_code, 200)
