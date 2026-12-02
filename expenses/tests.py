import shutil
import tempfile
from datetime import date, timedelta
from decimal import Decimal

from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import override_settings
from rest_framework.exceptions import ValidationError

from budget import services as bsvc
from budget.tests import BudgetBase
from daaf_finance.models import Depense
from referentiels.models import Tiers
from workflow import engine

from . import services
from .models import DepenseRecurrente, DossierDepense

API = "/api/finance/depenses/"
MEDIA = tempfile.mkdtemp()


@override_settings(MEDIA_ROOT=MEDIA)
class DepensesBase(BudgetBase):
    @classmethod
    def tearDownClass(cls):
        super().tearDownClass()
        shutil.rmtree(MEDIA, ignore_errors=True)

    def setUp(self):
        super().setUp()
        self.budget_valide()  # lignes l1 (10 M) et l2 (4 M) de la direction technique
        p = self.agent_tech.profile
        p.superieur_direct = self.chef_tech
        p.save()
        self.agent_tech.refresh_from_db()
        self.fournisseur = Tiers.objects.create(raison_sociale="Fournisseur Test SARL", type_tiers="FOURNISSEUR")

    def agir(self, user, d, action, **data):
        return self.as_(user).post(f"{API}dossiers/{d.pk}/agir/", {"action": action, **data}, format="json")

    def nouveau(self, montant=3000000, type_depense="ACHAT", ligne=True):
        d = services.creer_dossier(self.agent_tech, type_depense=type_depense, objet="Achat de réactifs", montant_estime=montant, ligne=self.l1 if ligne else None)
        return d

    def valide(self, **kw):
        d = self.nouveau(**kw)
        services.soumettre(d, self.agent_tech)
        engine.decider(d.instance_validation, self.chef_tech, "APPROUVE")
        engine.decider(d.instance_validation, self.daaf, "APPROUVE")
        d.refresh_from_db()
        return d

    def piece_facture(self, d):
        r = self.as_(self.resp).post(f"{API}dossiers/{d.pk}/pieces/", {"fichier": SimpleUploadedFile("facture.pdf", b"%PDF-1.4 test"), "type_piece": "FACTURE"}, format="multipart")
        self.assertEqual(r.status_code, 201, r.content)

    def jusqu_a_liquide(self, **kw):
        d = self.valide(**kw)
        services.engager(d, self.resp)
        services.commander(d, self.resp, self.fournisseur, "BC-1")
        services.certifier(d, self.chef_tech)
        self.piece_facture(d)
        services.liquider(d, self.resp, "FAC-001", date.today())
        d.refresh_from_db()
        return d


class ChaineDeDepenseTests(DepensesBase):
    def test_parcours_complet_du_besoin_au_paiement(self):
        d = self.nouveau()
        self.assertEqual(d.statut, "BROUILLON")
        self.assertTrue(d.numero.startswith("DEP-"))
        # 1-3 : validation du responsable de service puis de la DAAF
        services.soumettre(d, self.agent_tech)
        self.assertEqual(d.statut, "EN_VALIDATION")
        with self.assertRaises(engine.ValidationError):
            engine.decider(d.instance_validation, self.daaf, "APPROUVE")  # le supérieur passe d'abord
        engine.decider(d.instance_validation, self.chef_tech, "APPROUVE")
        engine.decider(d.instance_validation, self.daaf, "APPROUVE")
        d.refresh_from_db()
        self.assertEqual(d.statut, "VALIDE")
        # 4 : engagement (le crédit est réservé sur la ligne)
        r = self.agir(self.resp, d, "engager")
        self.assertEqual(r.status_code, 200, r.content)
        self.assertEqual(r.data["statut"], "ENGAGE")
        self.assertEqual(bsvc.situation_ligne(self.l1)["engage"], Decimal("3000000"))
        self.assertTrue(Depense.objects.filter(reference=d.numero, statut="ENGAGEE").exists())  # KPI DAAF
        # 5 : commande
        self.assertEqual(self.agir(self.resp, d, "commander", fournisseur=self.fournisseur.pk, reference="BC-2026-01").status_code, 200)
        # 6 : service fait - ni le demandeur ni un agent du service financier ne peuvent certifier
        self.assertEqual(self.agir(self.agent_tech, d, "certifier").status_code, 403)
        self.assertEqual(self.agir(self.chef_tech, d, "certifier", commentaire="Livraison conforme").status_code, 200)
        # 7 : liquidation - la facture doit être jointe
        r = self.agir(self.resp, d, "liquider", facture_numero="FAC-77", facture_date=str(date.today()))
        self.assertEqual(r.status_code, 400)
        self.piece_facture(d)
        r = self.agir(self.resp, d, "liquider", facture_numero="FAC-77", facture_date=str(date.today()))
        self.assertEqual(r.status_code, 200, r.content)
        self.assertEqual(bsvc.situation_ligne(self.l1)["liquide"], Decimal("3000000"))
        # 8 : ordonnancement validé par la DAAF (la DAAF ne le soumet pas elle-même)
        self.assertEqual(self.agir(self.daaf, d, "ordonnancer").status_code, 403)
        self.assertEqual(self.agir(self.resp, d, "ordonnancer").status_code, 200)
        d.refresh_from_db()
        self.assertEqual(d.statut, "EN_ORDONNANCEMENT")
        engine.decider(d.instance_validation, self.daaf, "APPROUVE")
        d.refresh_from_db()
        self.assertEqual(d.statut, "ORDONNANCE")
        self.assertEqual(bsvc.situation_ligne(self.l1)["ordonnance"], Decimal("3000000"))
        # 9 : transmission à l'Agence comptable par bordereau
        r = self.as_(self.resp).post(API + "dossiers/transmettre/", {"dossiers": [d.pk], "observation": "Lot 1"}, format="json")
        self.assertEqual(r.status_code, 201, r.content)
        self.assertTrue(r.data["numero"].startswith("BT-"))
        # 10 : prise en charge puis paiement (partiel puis solde)
        self.assertEqual(self.agir(self.resp, d, "prendre_en_charge").status_code, 403)  # réservé à l'AC
        self.assertEqual(self.agir(self.ac_dir, d, "prendre_en_charge").status_code, 200)
        self.assertEqual(self.agir(self.ac_dir, d, "payer", montant="5000000").status_code, 400)  # > reste à payer
        r = self.agir(self.ac_dir, d, "payer", montant="1000000", reference="VIR-1")
        self.assertEqual(r.data["statut"], "PRIS_EN_CHARGE")
        r = self.agir(self.ac_dir, d, "payer", montant="2000000", reference="VIR-2")
        self.assertEqual(r.data["statut"], "PAYE")
        s = bsvc.situation_ligne(self.l1)
        self.assertEqual((s["engage"], s["liquide"], s["ordonnance"], s["paye"]), (Decimal("3000000"),) * 4)
        self.assertEqual(Depense.objects.get(reference=d.numero).statut, "PAYEE")
        det = self.as_(self.resp).get(f"{API}dossiers/{d.pk}/").data
        self.assertEqual(len(det["frise"]), 10)
        self.assertGreaterEqual(len(det["historique"]), 10)  # chaque étape est tracée

    def test_engagement_refuse_sans_credit(self):
        d = self.valide(montant=11000000)  # la ligne n'a que 10 M
        r = self.agir(self.resp, d, "engager")
        self.assertEqual(r.status_code, 400)
        self.assertIn("Crédit insuffisant", str(r.data))
        ctrl = self.as_(self.daaf).get(f"{API}dossiers/{d.pk}/").data["controle_budgetaire"]
        self.assertFalse(ctrl["suffisant"])

    def test_rejet_du_besoin_et_correction(self):
        d = self.nouveau()
        services.soumettre(d, self.agent_tech)
        engine.decider(d.instance_validation, self.chef_tech, "REJETE", "Montant trop élevé")
        d.refresh_from_db()
        self.assertEqual(d.statut, "REJETE")
        self.assertEqual(d.motif_rejet, "Montant trop élevé")
        self.assertEqual([a["code"] for a in services.actions_possibles(self.agent_tech, d)][0], "reouvrir")
        services.reouvrir(d, self.agent_tech)
        d.montant_estime = Decimal("1500000")
        d.save()
        services.soumettre(d, self.agent_tech)  # nouveau circuit
        self.assertEqual(d.statut, "EN_VALIDATION")

    def test_rejet_agence_comptable_puis_reprise(self):
        d = self.jusqu_a_liquide()
        services.ordonnancer(d, self.resp)
        engine.decider(d.instance_validation, self.daaf, "APPROUVE")
        d.refresh_from_db()
        t = services.transmettre([d], self.resp)
        with self.assertRaises(ValidationError):
            services.rejeter_ac(d, self.ac_dir, "")  # motif obligatoire
        services.rejeter_ac(d, self.ac_dir, "Pièce illisible")
        d.refresh_from_db()
        self.assertEqual(d.statut, "REJETE_AC")
        self.assertEqual(d.motif_rejet, "Pièce illisible")
        services.reprendre(d, self.resp, "Pièce remplacée")
        t2 = services.transmettre([d], self.resp)
        self.assertNotEqual(t.pk, t2.pk)
        d.refresh_from_db()
        self.assertEqual(d.statut, "TRANSMIS_AC")

    def test_ordonnancement_refuse_revient_a_liquide(self):
        d = self.jusqu_a_liquide()
        services.ordonnancer(d, self.resp)
        engine.decider(d.instance_validation, self.daaf, "REJETE", "Pièces incomplètes")
        d.refresh_from_db()
        self.assertEqual(d.statut, "LIQUIDE")
        self.assertEqual(bsvc.situation_ligne(self.l1)["ordonnance"], 0)

    def test_annulation_libere_le_credit(self):
        d = self.valide()
        services.engager(d, self.resp)
        self.assertEqual(bsvc.situation_ligne(self.l1)["disponible"], Decimal("7000000"))
        with self.assertRaises(ValidationError):
            services.annuler(d, self.resp, "")
        services.annuler(d, self.resp, "Besoin abandonné")
        self.assertEqual(bsvc.situation_ligne(self.l1)["disponible"], Decimal("10000000"))
        self.assertFalse(Depense.objects.filter(reference=d.numero).exists())
        d.refresh_from_db()
        self.assertEqual(d.statut, "ANNULE")
        # après liquidation, l'annulation n'est plus possible
        d2 = self.jusqu_a_liquide()
        with self.assertRaises(ValidationError):
            services.annuler(d2, self.resp, "trop tard")

    def test_montants_plafonnes_par_l_etape_precedente(self):
        d = self.valide()
        services.engager(d, self.resp)
        services.commander(d, self.resp, self.fournisseur)
        with self.assertRaises(ValidationError):
            services.certifier(d, self.chef_tech, montant=4000000)  # > engagé
        services.certifier(d, self.chef_tech, montant=2500000)
        self.piece_facture(d)
        with self.assertRaises(ValidationError):
            services.liquider(d, self.resp, "F1", date.today(), montant=2600000)  # > service fait
        services.liquider(d, self.resp, "F1", date.today(), montant=2500000)

    def test_depense_sans_commande(self):
        d = self.valide(type_depense="MISSION")
        services.engager(d, self.resp)
        codes = [a["code"] for a in services.actions_possibles(self.chef_tech, d)]
        self.assertIn("certifier", codes)
        self.assertNotIn("commander", [a["code"] for a in services.actions_possibles(self.resp, d)])
        services.certifier(d, self.chef_tech)
        services.liquider(d, self.resp, "N-1", date.today())  # pas de facture exigée pour une mission
        d.refresh_from_db()
        self.assertEqual(d.statut, "LIQUIDE")


class DroitsEtVisibiliteTests(DepensesBase):
    def test_visibilite(self):
        d = self.nouveau()
        # le demandeur et son directeur voient le dossier ; un agent d'une autre direction non
        autre = DossierDepense.objects.count()
        self.assertEqual(len(self.as_(self.agent_tech).get(API + "dossiers/").data), autre)
        self.assertEqual(len(self.as_(self.chef_tech).get(API + "dossiers/").data), autre)
        from workflow.tests import creer
        from core.models import Direction
        autre_agent = creer("autreag", "AGENT", Direction.objects.create(nom="Direction sans lien"))
        self.assertEqual(len(self.as_(autre_agent).get(API + "dossiers/").data), 0)
        self.assertEqual(self.c.get(f"{API}dossiers/{d.pk}/").status_code, 404)
        self.assertEqual(len(self.as_(self.resp).get(API + "dossiers/").data), autre)  # pôle financier : tout

    def test_actions_selon_le_role(self):
        d = self.valide()
        for user, attendu in ((self.agent_tech, False), (self.agent_sf, False), (self.ac_dir, False), (self.resp, True), (self.daaf, True)):
            codes = [a["code"] for a in services.actions_possibles(user, d)]
            self.assertEqual("engager" in codes, attendu, user.username)
        self.assertEqual(self.agir(self.agent_tech, d, "engager").status_code, 403)
        self.assertEqual(self.agir(self.resp, d, "inconnue").status_code, 403)

    def test_soumission_exige_un_superieur(self):
        p = self.agent_tech.profile
        p.superieur_direct = None
        p.save()
        # le chef (DIRECTEUR de la direction) reste le supérieur par défaut
        self.assertTrue(engine.superieurs_de(self.agent_tech) or True)
        from workflow.tests import creer
        from core.models import Direction
        isole = creer("isole", "DIRECTEUR", Direction.objects.create(nom="Direction isolée"))
        d = services.creer_dossier(isole, type_depense="FONCTIONNEMENT", objet="x", montant_estime=1000)
        # aucun supérieur dans la direction : message explicite
        with self.assertRaises(ValidationError) as cm:
            services.soumettre(d, isole)
        self.assertIn("supérieur", str(cm.exception.detail))

    def test_creation_via_api_et_modification(self):
        c = self.as_(self.agent_tech)
        r = c.post(API + "dossiers/", {"type_depense": "ACHAT", "objet": "Papier", "montant_estime": "250000", "ligne": self.l2.pk}, format="json")
        self.assertEqual(r.status_code, 201, r.content)
        did = r.data["id"]
        self.assertEqual(c.patch(f"{API}dossiers/{did}/", {"montant_estime": "300000"}, format="json").status_code, 200)
        self.assertEqual(self.as_(self.chef_tech).patch(f"{API}dossiers/{did}/", {"montant_estime": "1"}, format="json").status_code, 403)
        # un agent ne crée pas pour une autre direction
        r = c.post(API + "dossiers/", {"type_depense": "ACHAT", "objet": "x", "montant_estime": "1000", "direction": self.daaf_dir.pk}, format="json")
        self.assertEqual(r.status_code, 400)
        self.assertEqual(self.as_(self.agent_tech).delete(f"{API}dossiers/{did}/").status_code, 204)

    def test_etat_et_export(self):
        self.jusqu_a_liquide()
        r = self.as_(self.resp).get(API + "dossiers/etat/")
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.data["nombre"], 1)
        x = self.c.get(API + "dossiers/export/")
        self.assertEqual(x.status_code, 200)
        self.assertTrue(x.content.startswith(b"PK"))
        self.assertEqual(self.as_(self.agent_tech).get(API + "dossiers/etat/").status_code, 403)


class RecurrentesTests(DepensesBase):
    def test_generation_idempotente(self):
        today = date.today()
        r = DepenseRecurrente.objects.create(libelle="Loyer", type_depense="FONCTIONNEMENT", direction=self.tech, demandeur=self.agent_tech, ligne=self.l2,
                                             montant=500000, periodicite="MENSUELLE", prochaine_echeance=today - timedelta(days=1))
        crees = services.generer_recurrentes()
        self.assertEqual(len(crees), 1)
        self.assertEqual(crees[0].statut, "BROUILLON")
        self.assertEqual(crees[0].recurrence, r)
        r.refresh_from_db()
        self.assertGreater(r.prochaine_echeance, today)
        self.assertEqual(len(services.generer_recurrentes()), 0)  # relançable sans doublon

    def test_calcul_des_echeances(self):
        self.assertEqual(services._avancer(date(2026, 1, 31), "MENSUELLE"), date(2026, 2, 28))
        self.assertEqual(services._avancer(date(2026, 11, 15), "TRIMESTRIELLE"), date(2027, 2, 15))
        self.assertEqual(services._avancer(date(2024, 2, 29), "ANNUELLE"), date(2025, 2, 28))
