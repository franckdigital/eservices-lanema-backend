from datetime import timedelta
from decimal import Decimal

from django.core.management import call_command
from django.test import TestCase
from django.utils import timezone
from rest_framework.exceptions import ValidationError
from rest_framework.test import APIClient

from core.models import Direction
from expenses import services as dep
from referentiels.models import ExerciceBudgetaire, Parametre, Tiers
from workflow import engine
from workflow.tests import creer

from . import services
from .models import Avenant, Garantie, LignePlan, Marche, QualificationFournisseur

API = "/api/finance/marches/"
AUJ = timezone.localdate()


def rows(r):
    return r.data["results"] if isinstance(r.data, dict) and "results" in r.data else r.data


class Base(TestCase):
    @classmethod
    def setUpTestData(cls):
        call_command("setup_daaf_lot1", "--sans-tiers", verbosity=0)
        cls.daaf_dir = Direction.objects.get(nom="Direction Administrative et Financière - DAAF")
        cls.sf = Direction.objects.get(nom="DAAF — Service financier")
        cls.tech = Direction.objects.create(nom="Direction technique test")
        cls.daaf = creer("daaf", "DIRECTEUR", cls.daaf_dir)
        cls.resp = creer("resp", "CHEF_SERVICE", cls.sf)
        cls.chef = creer("chef", "DIRECTEUR", cls.tech)
        cls.agent = creer("agent", "AGENT", cls.tech)
        cls.ex = ExerciceBudgetaire.objects.get(est_courant=True)
        cls.f1 = Tiers.objects.create(raison_sociale="Alpha SARL", type_tiers="FOURNISSEUR")
        cls.f2 = Tiers.objects.create(raison_sociale="Beta SA", type_tiers="FOURNISSEUR")
        cls.f3 = Tiers.objects.create(raison_sociale="Gamma", type_tiers="FOURNISSEUR")

    def setUp(self):
        self.c = APIClient()

    def as_(self, u):
        self.c.force_authenticate(u)
        return self.c

    def marche(self, montant=1000000, procedure="AOO"):
        return services.creer_marche(self.resp, objet="Réactifs", montant_estime=montant, direction=self.tech, exercice=self.ex, procedure=procedure, nature="FOURNITURES")

    def jusqu_attribue(self, montant=1000000):
        m = self.marche(montant)
        services.lancer(m, self.resp, AUJ + timedelta(days=10), "AO-1")
        o1 = services.enregistrer_offre(m, self.resp, self.f1, 900000)
        o2 = services.enregistrer_offre(m, self.resp, self.f2, 800000)
        services.cloturer_offres(m, self.resp)
        services.evaluer(m, self.resp, [{"offre": o1.pk, "note_technique": 90}, {"offre": o2.pk, "note_technique": 70}])
        m.refresh_from_db()
        return m, o1, o2

    def attribuer(self, m, offre):
        services.proposer_attribution(m, self.resp, offre)
        m.refresh_from_db()
        engine.decider(m.instance_validation, self.daaf, "APPROUVE")
        m.refresh_from_db()
        return m

    def en_execution(self, montant=1000000, **contrat):
        m, o1, _ = self.jusqu_attribue(montant)
        self.attribuer(m, o1)
        services.contractualiser(m, self.resp, AUJ, **contrat)
        services.demarrer_execution(m, self.resp, AUJ)
        m.refresh_from_db()
        return m


class ProcedureTests(Base):
    def test_besoin_plan_marche(self):
        b = services.creer_besoin(self.chef, objet="Verrerie", montant_estime=500000, direction=self.tech, nature="FOURNITURES")
        with self.assertRaises(ValidationError):
            services.integrer_au_plan(b, self.resp)  # pas encore retenu
        with self.assertRaises(ValidationError):
            services.decider_besoin(b, self.resp, "REJETE", "")
        services.decider_besoin(b, self.resp, "RETENU")
        ligne = services.integrer_au_plan(b, self.resp, procedure="DEMANDE_COTATION")
        b.refresh_from_db()
        self.assertEqual((b.statut, ligne.statut), ("INTEGRE", "PLANIFIE"))
        m = services.creer_marche(self.resp, ligne=ligne)
        ligne.refresh_from_db()
        self.assertEqual((ligne.statut, m.objet, m.montant_estime), ("LANCE", "Verrerie", Decimal("500000.00")))
        self.assertTrue(m.numero.startswith("MAR-"))
        with self.assertRaises(ValidationError):
            services.creer_marche(self.resp, ligne=ligne)  # déjà lancée

    def test_procedure_suggeree_selon_seuils_parametres(self):
        self.assertIsNone(services.procedure_suggeree(10_000_000))  # seuils non définis : aucune invention
        Parametre.objects.filter(cle="marche_seuil_cotation").update(valeur="5000000")
        self.assertEqual(services.procedure_suggeree(1_000_000), "DEMANDE_COTATION")
        self.assertEqual(services.procedure_suggeree(9_000_000), "AOO")

    def test_offres_evaluation_et_attribution(self):
        m = self.marche()
        with self.assertRaises(ValidationError):
            services.enregistrer_offre(m, self.resp, self.f1, 1)  # pas lancé
        services.lancer(m, self.resp, AUJ + timedelta(days=5))
        o1 = services.enregistrer_offre(m, self.resp, self.f1, 900000)
        with self.assertRaises(ValidationError):
            services.enregistrer_offre(m, self.resp, self.f1, 800000)  # doublon
        with self.assertRaises(ValidationError):
            services.enregistrer_offre(m, self.resp, self.f2, 800000, AUJ + timedelta(days=6))  # hors délai
        o2 = services.enregistrer_offre(m, self.resp, self.f2, 800000)
        Parametre.objects.filter(cle="marche_offres_minimum").update(valeur="3")
        with self.assertRaises(ValidationError):
            services.cloturer_offres(m, self.resp)
        Parametre.objects.filter(cle="marche_offres_minimum").update(valeur="2")
        services.cloturer_offres(m, self.resp)
        with self.assertRaises(ValidationError):
            services.evaluer(m, self.resp, [{"offre": o1.pk, "note_technique": 90}])  # note manquante pour o2
        services.evaluer(m, self.resp, [{"offre": o1.pk, "note_technique": 90}, {"offre": o2.pk, "note_technique": 60}])
        o1.refresh_from_db(), o2.refresh_from_db()
        # pondération 70/30 : o1 = 90*.7 + (800/900*100)*.3 = 63 + 26.67 = 89.67 ; o2 = 42 + 30 = 72
        self.assertEqual((o1.rang, o2.rang), (1, 2))
        self.assertEqual(o1.note_globale, Decimal("89.67"))
        self.assertEqual(o2.note_financiere, Decimal("100.00"))
        m.refresh_from_db()
        # la DAAF ne propose pas elle-même l'attribution
        with self.assertRaises(ValidationError):
            services.proposer_attribution(m, self.daaf, o1)
        services.proposer_attribution(m, self.resp, o1)
        m.refresh_from_db()
        self.assertEqual(m.statut, "ATTRIBUTION")
        engine.decider(m.instance_validation, self.daaf, "REJETE", "Revoir")
        m.refresh_from_db()
        self.assertEqual((m.statut, m.attributaire), ("EVALUATION", None))
        services.proposer_attribution(m, self.resp, o1)
        m.refresh_from_db()
        engine.decider(m.instance_validation, self.daaf, "APPROUVE")
        m.refresh_from_db()
        self.assertEqual((m.statut, m.attributaire, m.montant_attribue), ("ATTRIBUE", self.f1, Decimal("900000.00")))
        self.assertEqual(LignePlan.objects.count(), 0)

    def test_offre_rejetee_et_fournisseur_inapte(self):
        m, o1, o2 = self.jusqu_attribue()
        services.qualifier_fournisseur(self.f1, self.resp, "SUSPENDU", "Défaut de livraison")
        self.f1.refresh_from_db()
        self.assertTrue(self.f1.bloque)
        with self.assertRaises(ValidationError):
            services.proposer_attribution(m, self.resp, o1)
        with self.assertRaises(ValidationError):
            services.qualifier_fournisseur(self.f2, self.resp, "LISTE_NOIRE", "")  # motif requis
        services.evaluer(m, self.resp, [{"offre": o1.pk, "recevable": False, "motif_rejet": "Hors sujet"}, {"offre": o2.pk, "note_technique": 80}])
        o1.refresh_from_db()
        with self.assertRaises(ValidationError):
            services.proposer_attribution(m, self.resp, o1)  # rejetée
        services.proposer_attribution(m, self.resp, o2)

    def test_documents_expires_bloquent_l_attribution(self):
        m, o1, _ = self.jusqu_attribue()
        services.qualifier_fournisseur(self.f1, self.resp, "AGREE", regularite_fiscale_jusqu=AUJ - timedelta(days=1))
        with self.assertRaises(ValidationError):
            services.proposer_attribution(m, self.resp, o1)

    def test_infructueux_et_gre_a_gre(self):
        m = self.marche()
        services.lancer(m, self.resp, AUJ + timedelta(days=5))
        with self.assertRaises(ValidationError):
            services.clore_sans_suite(m, self.resp, "INFRUCTUEUX", "")
        services.clore_sans_suite(m, self.resp, "INFRUCTUEUX", "Aucune offre")
        g = self.marche(procedure="GRE_A_GRE")
        with self.assertRaises(ValidationError):
            services.lancer(g, self.resp)  # justification obligatoire
        g.description = "Fournisseur exclusif"
        g.save()
        services.lancer(g, self.resp)
        o = services.enregistrer_offre(g, self.resp, self.f1, 500000)
        services.proposer_attribution(g, self.resp, o)  # pas d'évaluation comparative


class ExecutionTests(Base):
    def test_contrat_avenants_garanties(self):
        m = self.en_execution(taux_penalite_jour=Decimal("0.1"), delai_execution_jours=30)
        c = m.contrat
        self.assertEqual((m.statut, c.statut, c.montant_initial), ("EN_EXECUTION", "EN_COURS", Decimal("900000.00")))
        a = services.proposer_avenant(c, self.resp, "Quantité supplémentaire", 100000, 10)
        self.assertEqual(services.montant_actuel(c), Decimal("900000.00"))  # pas encore approuvé
        with self.assertRaises(ValidationError):
            services.decider_avenant(a, self.resp, "APPROUVE")  # seule la DAAF
        services.decider_avenant(a, self.daaf, "APPROUVE")
        self.assertEqual(services.montant_actuel(c), Decimal("1000000.00"))
        self.assertEqual(services.date_fin_contractuelle(c), AUJ + timedelta(days=40))
        Parametre.objects.filter(cle="marche_plafond_avenants_pct").update(valeur="15")
        with self.assertRaises(ValidationError):
            services.proposer_avenant(c, self.resp, "Trop", 100000)  # 200 000 > 15 % de 900 000
        g = Garantie.objects.create(contrat=c, type_garantie="BONNE_EXECUTION", montant=90000, date_echeance=AUJ + timedelta(days=10))
        self.assertTrue(any("garantie" in x["titre"] for x in services.alertes()))
        services.liberer_garantie(g, self.resp)
        with self.assertRaises(ValidationError):
            services.liberer_garantie(g, self.resp)

    def test_commandes_livraisons_reception(self):
        m = self.en_execution()
        c = m.contrat
        cmd = services.passer_commande(c, self.resp, "CMD-1", "Lot 1", 500000, date_livraison_prevue=AUJ + timedelta(days=5))
        with self.assertRaises(ValidationError):
            services.passer_commande(c, self.resp, "CMD-2", "Trop", 500000)  # 1 000 000 > 900 000
        services.enregistrer_livraison(cmd, self.resp, 200000)
        cmd.refresh_from_db()
        self.assertEqual(cmd.statut, "PARTIELLE")
        with self.assertRaises(ValidationError):
            services.enregistrer_livraison(cmd, self.resp, 400000)  # dépasse la commande
        services.enregistrer_livraison(cmd, self.resp, 300000)
        cmd.refresh_from_db()
        self.assertEqual(cmd.statut, "LIVREE")
        with self.assertRaises(ValidationError):
            services.enregistrer_reception(c, self.resp, "DEFINITIVE")  # provisoire d'abord
        services.enregistrer_reception(c, self.resp, "PROVISOIRE")
        services.enregistrer_reception(c, self.resp, "DEFINITIVE")
        m.refresh_from_db(), c.refresh_from_db()
        self.assertEqual((m.statut, c.statut), ("RECEPTIONNE", "TERMINE"))
        services.cloturer_marche(m, self.resp)
        m.refresh_from_db()
        self.assertEqual(m.statut, "CLOTURE")

    def test_penalite_de_retard_plafonnee(self):
        m = self.en_execution(taux_penalite_jour=Decimal("1"), plafond_penalite_pct=Decimal("5"), delai_execution_jours=10)
        c = m.contrat
        with self.assertRaises(ValidationError):
            services.calculer_penalite_retard(c, self.resp)  # pas de retard
        c.date_demarrage = AUJ - timedelta(days=20)  # 10 jours de retard
        c.save()
        self.assertEqual(services.retard_jours(c), 10)
        p = services.calculer_penalite_retard(c, self.resp)
        self.assertEqual(p.montant, Decimal("45000.00"))  # 10 j x 1 % = 10 % = 90 000, plafonné à 5 % de 900 000
        services.decider_penalite(p, self.resp, "APPLIQUEE")
        self.assertEqual(services.total_penalites(c), Decimal("45000.00"))
        with self.assertRaises(ValidationError):
            services.calculer_penalite_retard(c, self.resp)  # plafond atteint
        self.assertTrue(any("retard" in a["titre"] for a in services.alertes()))

    def test_depenses_rattachees_au_marche(self):
        m = self.en_execution()
        d = dep.creer_dossier(self.chef, type_depense="ACHAT", objet="Livraison", montant_estime=400000, marche=m)
        self.assertEqual(d.marche, m)
        with self.assertRaises(ValidationError):
            dep.creer_dossier(self.chef, type_depense="ACHAT", objet="Trop", montant_estime=600000, marche=m)  # 400 000 + 600 000 > 900 000
        autre = self.marche()
        with self.assertRaises(ValidationError):
            dep.creer_dossier(self.chef, type_depense="ACHAT", objet="Hors contrat", montant_estime=1, marche=autre)  # pas en exécution
        with self.assertRaises(ValidationError):
            services.verifier_fournisseur_depense(d, self.f2)  # le contrat est avec Alpha
        services.verifier_fournisseur_depense(d, self.f1)
        e = services.execution(m)
        self.assertEqual(e["montant_contrat"], Decimal("900000.00"))


class ApiTests(Base):
    def test_droits_et_parcours_api(self):
        c = self.as_(self.agent)
        self.assertEqual(c.get(API + "marches/").status_code, 403)
        self.assertEqual(c.get(API + "dashboard/").status_code, 403)
        c = self.as_(self.chef)  # un responsable de direction exprime ses besoins
        r = c.post(API + "besoins/", {"objet": "Ordinateurs", "nature": "FOURNITURES", "montant_estime": 3000000}, format="json")
        self.assertEqual(r.status_code, 201, r.content)
        bid = r.data["id"]
        self.assertEqual(len(rows(c.get(API + "besoins/"))), 1)
        self.assertEqual(c.post(API + f"besoins/{bid}/decider/", {"decision": "RETENU"}, format="json").status_code, 403)
        c = self.as_(self.resp)
        self.assertEqual(c.post(API + f"besoins/{bid}/decider/", {"decision": "RETENU"}, format="json").status_code, 200)
        r = c.post(API + f"besoins/{bid}/integrer-au-plan/", {"procedure": "AOO"}, format="json")
        self.assertEqual(r.status_code, 201, r.content)
        r = c.post(API + f"plan/{r.data['id']}/creer-marche/")
        self.assertEqual(r.status_code, 201, r.content)
        mid = r.data["id"]
        self.assertIn("lancer", r.data["actions"])
        self.assertEqual(c.post(API + f"marches/{mid}/agir/", {"action": "commande"}, format="json").status_code, 400)
        r = c.post(API + f"marches/{mid}/agir/", {"action": "lancer", "date_limite_offres": str(AUJ + timedelta(days=7))}, format="json")
        self.assertEqual((r.status_code, r.data["statut"]), (200, "LANCE"))
        r = c.post(API + f"marches/{mid}/agir/", {"action": "offre", "soumissionnaire": self.f1.pk, "montant": 2800000}, format="json")
        self.assertEqual(r.status_code, 200, r.content)
        oid = r.data["resultat"]["id"]
        self.assertEqual(c.post(API + f"marches/{mid}/agir/", {"action": "cloturer_offres"}, format="json").data["statut"], "OFFRES_RECUES")
        r = c.post(API + f"marches/{mid}/agir/", {"action": "evaluer", "notes": [{"offre": oid, "note_technique": 85}]}, format="json")
        self.assertEqual((r.status_code, r.data["statut"]), (200, "EVALUATION"))
        r = c.post(API + f"marches/{mid}/agir/", {"action": "proposer", "offre": oid}, format="json")
        self.assertEqual((r.status_code, r.data["statut"]), (200, "ATTRIBUTION"))
        marche = Marche.objects.get(pk=mid)
        engine.decider(marche.instance_validation, self.daaf, "APPROUVE")
        d = c.get(API + f"marches/{mid}/").data
        self.assertEqual(d["statut"], "ATTRIBUE")
        self.assertEqual(len(d["historique"]), 7)
        r = c.post(API + f"marches/{mid}/agir/", {"action": "contractualiser", "delai_execution_jours": 60}, format="json")
        self.assertEqual(r.status_code, 200, r.content)
        self.assertEqual(r.data["contrat"]["montant_initial"], "2800000.00")
        self.assertEqual(c.get(API + "suivi/").status_code, 200)
        x = c.get(API + "suivi/?fmt=xlsx")
        self.assertTrue(x.content.startswith(b"PK"))
        dash = c.get(API + "dashboard/").data
        self.assertEqual(dash["marches"], 1)
        self.assertEqual(c.get(API + "alertes/").status_code, 200)
        self.assertEqual(c.get(API + "parametres/").data["marche_ponderation_technique"], 70)

    def test_repertoire_fournisseurs(self):
        c = self.as_(self.resp)
        r = c.post(API + f"fournisseurs/{self.f1.pk}/qualifier/", {"statut": "AGREE", "categories": "Réactifs", "regularite_fiscale_jusqu": str(AUJ + timedelta(days=200))}, format="json")
        self.assertEqual(r.status_code, 200, r.content)
        self.assertEqual(r.data["qualification"]["statut"], "AGREE")
        self.assertEqual(c.post(API + f"fournisseurs/{self.f1.pk}/evaluations/", {"note": 4, "commentaire": "Livraison conforme"}, format="json").status_code, 201)
        self.assertEqual(c.post(API + f"fournisseurs/{self.f1.pk}/evaluations/", {"note": 9}, format="json").status_code, 400)
        fiche = c.get(API + f"fournisseurs/{self.f1.pk}/").data["fiche"]
        self.assertEqual((fiche["note_moyenne"], len(fiche["documents"])), (4.0, 1))
        self.assertEqual(len(rows(c.get(API + "fournisseurs/?statut=AGREE"))), 1)
        self.assertEqual(QualificationFournisseur.objects.count(), 1)
