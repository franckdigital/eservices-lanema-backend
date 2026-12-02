import tempfile
from datetime import date, timedelta
from decimal import Decimal

from django.core.files.uploadedfile import SimpleUploadedFile
from django.core.management import call_command
from django.test import TestCase, override_settings
from django.utils import timezone
from rest_framework.exceptions import ValidationError
from rest_framework.test import APIClient

from budget.models import LigneBudgetaire, MouvementExecution
from core.models import Direction
from expenses.models import DossierDepense, PieceDossier
from referentiels.models import ExerciceBudgetaire, Parametre, Tiers
from revenue.models import Encaissement, TitreRecette
from workflow.tests import creer

from . import services
from .models import Audit, PointControle, RapportPeriodique, Recommandation

API = "/api/finance/pilotage/"
AUJ = timezone.localdate()
D = Decimal
MEDIA = tempfile.mkdtemp()


@override_settings(MEDIA_ROOT=MEDIA)
class Base(TestCase):
    @classmethod
    def setUpTestData(cls):
        call_command("setup_daaf_lot1", "--sans-tiers", verbosity=0)
        cls.daaf_dir = Direction.objects.get(nom="Direction Administrative et Financière - DAAF")
        cls.sf = Direction.objects.get(nom="DAAF — Service financier")
        cls.ac = Direction.objects.get(nom="Agence comptable")
        cls.tech = Direction.objects.create(nom="Direction technique test")
        cls.rh = Direction.objects.create(nom="Direction RH test")
        cls.daaf = creer("daaf", "DIRECTEUR", cls.daaf_dir)
        cls.resp = creer("resp", "CHEF_SERVICE", cls.sf)
        cls.acdir = creer("acdir", "DIRECTEUR", cls.ac)
        cls.chef = creer("chef", "DIRECTEUR", cls.tech)
        cls.agent = creer("agent", "AGENT", cls.tech)
        cls.ex = ExerciceBudgetaire.objects.get(est_courant=True)
        cls.fourn = Tiers.objects.create(raison_sociale="Fournisseur pilotage", type_tiers="FOURNISSEUR")
        cls.client_ = Tiers.objects.create(raison_sociale="Client pilotage", type_tiers="CLIENT")

    def setUp(self):
        self.c = APIClient()

    def as_(self, u):
        self.c.force_authenticate(u)
        return self.c

    def dossier(self, montant, statut="LIQUIDE", paye=None, facture="", jour=None, fournisseur=None, engage=None):
        jour = jour or AUJ
        return DossierDepense.objects.create(exercice=self.ex, direction=self.tech, demandeur=self.agent, type_depense="ACHAT", objet="Achat test", montant_estime=montant,
                                             montant_engage=engage if engage is not None else montant, montant_liquide=montant, montant_paye=paye, statut=statut, fournisseur=fournisseur or self.fourn,
                                             facture_numero=facture, liquide_le=jour, engage_le=jour, date_paiement=jour if paye else None)

    def regles(self):
        return {a["regle"] for a in services.anomalies()}


class AnomaliesTests(Base):
    def test_regles_depenses(self):
        self.assertEqual(services.anomalies(), [])
        self.dossier(D("100000"), facture="F-001")
        self.dossier(D("100000"), facture="f-001 ")  # même facture (casse et espaces ignorés)
        self.dossier(D("50000"), statut="PAYE", paye=D("60000"))  # payé > liquidé, sans facture
        bloque = Tiers.objects.create(raison_sociale="Fournisseur bloqué", type_tiers="FOURNISSEUR", bloque=True, motif_blocage="Liste noire")
        self.dossier(D("30000"), fournisseur=bloque)
        r = self.regles()
        self.assertTrue({"DOUBLON_FACTURE", "PAIEMENT_SUPERIEUR", "PAYE_SANS_FACTURE", "FOURNISSEUR_BLOQUE"} <= r)
        self.assertNotIn("FRACTIONNEMENT", r)  # seuil non défini : règle inactive
        payee = DossierDepense.objects.get(statut="PAYE")
        PieceDossier.objects.create(dossier=payee, type_piece="FACTURE", fichier=SimpleUploadedFile("f.pdf", b"%PDF"))
        self.assertNotIn("PAYE_SANS_FACTURE", self.regles())

    def test_fractionnement_et_doublon_de_montant(self):
        Parametre.objects.filter(cle="marche_seuil_cotation").update(valeur="1000000")
        autre = Tiers.objects.create(raison_sociale="Fournisseur fractionné", type_tiers="FOURNISSEUR")
        for _ in range(3):
            self.dossier(D("400000"), fournisseur=autre, statut="ENGAGE")
        self.assertIn("FRACTIONNEMENT", self.regles())
        self.dossier(D("75000"), facture="A1")
        self.dossier(D("75000"), facture="A2", jour=AUJ - timedelta(days=3))
        self.assertIn("DOUBLON_MONTANT", self.regles())

    def test_budget_recettes_compta_paie(self):
        from payroll.models import AgentPaie, LignePaie, PeriodePaie, RubriquePaie
        from public_accounting import services as cpt
        from comptabilite_ecritures.models import CompteComptable, JournalComptable
        from public_accounting.models import Ecriture

        l = LigneBudgetaire.objects.create(exercice=self.ex, libelle="Ligne sans crédit", direction=self.tech)
        MouvementExecution.objects.create(ligne=l, type_mouvement="ENGAGEMENT", montant=D("10000"), date_mouvement=AUJ)
        t = TitreRecette.objects.create(exercice=self.ex, tiers=self.client_, direction=self.tech, libelle="Titre", montant_ht=D("1000"), montant_ttc=D("1000"), statut="ENCAISSE", montant_encaisse=D("1500"))
        e = cpt.creer_ecriture(self.acdir, journal=JournalComptable.objects.get(code="OD"), date_ecriture=AUJ, libelle="Vieille", lignes=[
            {"compte": CompteComptable.objects.get(numero="521"), "debit": 10}, {"compte": CompteComptable.objects.get(numero="706"), "credit": 10}])
        Ecriture.objects.filter(pk=e.pk).update(created_at=timezone.now() - timedelta(days=40))
        sb = RubriquePaie.objects.get(code="SB")
        a = AgentPaie.objects.create(matricule="X1", nom="Agent sorti", statut="SORTI", date_sortie=date(self.ex.date_debut.year, 1, 15))
        b = AgentPaie.objects.create(matricule="X2", nom="Agent augmenté")
        p1 = PeriodePaie.objects.create(exercice=self.ex, mois=2, importee_par=self.resp)
        p2 = PeriodePaie.objects.create(exercice=self.ex, mois=3, importee_par=self.resp)
        LignePaie.objects.create(periode=p1, agent=a, rubrique=sb, montant=D("100000"))
        LignePaie.objects.create(periode=p1, agent=b, rubrique=sb, montant=D("100000"))
        LignePaie.objects.create(periode=p2, agent=b, rubrique=sb, montant=D("150000"))
        self.assertTrue({"LIGNE_DEPASSEE", "ENCAISSEMENT_SUPERIEUR", "ECRITURES_ANCIENNES", "AGENT_SORTI_PAYE", "VARIATION_SALAIRE"} <= self.regles())

    def test_traitement(self):
        self.dossier(D("50000"), statut="PAYE", paye=D("60000"))
        a = [x for x in services.anomalies() if x["regle"] == "PAIEMENT_SUPERIEUR"][0]
        with self.assertRaises(ValidationError):
            services.traiter_anomalie(self.resp, a["cle"], "JUSTIFIEE", "")
        with self.assertRaises(ValidationError):
            services.traiter_anomalie(self.resp, "INCONNUE:1", "JUSTIFIEE", "x")
        services.traiter_anomalie(self.resp, a["cle"], "JUSTIFIEE", "Frais bancaires refacturés, pièce au dossier")
        self.assertNotIn("PAIEMENT_SUPERIEUR", self.regles())
        toutes = [x for x in services.anomalies(inclure_traitees=True) if x["regle"] == "PAIEMENT_SUPERIEUR"]
        self.assertEqual(toutes[0]["traitement"]["decision"], "Justifiée")


class SyntheseTests(Base):
    def test_synthese_indicateurs_tendances(self):
        debut = self.ex.date_debut
        t = TitreRecette.objects.create(exercice=self.ex, tiers=self.client_, direction=self.tech, libelle="Analyse", montant_ht=D("1000000"), montant_ttc=D("1000000"), statut="ENCAISSE",
                                        date_emission=AUJ - timedelta(days=20), montant_encaisse=D("1000000"))
        Encaissement.objects.create(titre=t, montant=D("1000000"), date_encaissement=AUJ - timedelta(days=5), mode="VIREMENT")
        TitreRecette.objects.create(exercice=self.ex, tiers=self.client_, direction=self.rh, libelle="Formation", montant_ht=D("1000000"), montant_ttc=D("1000000"), statut="EMIS", date_emission=AUJ - timedelta(days=10))
        self.dossier(D("400000"), statut="PAYE", paye=D("400000"), jour=AUJ - timedelta(days=1))
        DossierDepense.objects.filter(statut="PAYE").update(liquide_le=AUJ - timedelta(days=11))
        s = services.synthese(debut, AUJ)
        self.assertEqual((s["recettes"]["emis"], s["recettes"]["encaisse"], s["recettes"]["taux_recouvrement"], s["recettes"]["delai_moyen"]), (D("2000000.00"), D("1000000.00"), 50.0, 15))
        self.assertEqual((s["depenses"]["liquide"], s["depenses"]["paye"], s["depenses"]["delai_moyen_paiement"]), (D("400000.00"), D("400000.00"), 10))
        self.assertEqual(s["creances"]["total"], D("1000000.00"))
        k = {x["code"]: x for x in services.indicateurs(debut, AUJ, s)}
        self.assertEqual((k["RECOUVREMENT"]["statut"], k["DELAI_PAIEMENT"]["statut"], k["COUVERTURE"]["valeur"]), ("mauvais", "bon", 500.0))
        sd = services.synthese(debut, AUJ, self.rh)
        self.assertEqual((sd["recettes"]["emis"], sd["tresorerie"]), (D("1000000.00"), None))
        tr = services.tendances(6, AUJ)
        self.assertEqual(len(tr["mois"]), 6)
        self.assertEqual(sum((m["recettes"] for m in tr["mois"]), D("0")), D("2000000.00"))
        self.assertIn("variation_n1", tr["resume"]["recettes"])

    def test_tableaux(self):
        self.assertIn("indicateurs", services.tableau_dg())
        self.assertIn("budget_par_direction", services.tableau_daaf())
        self.assertIn("travail", services.tableau_ac())
        self.assertEqual(services.tableau_direction(self.tech)["direction"], "Direction technique test")


class AuditControleTests(Base):
    def test_cycle_recommandation(self):
        a = services.creer_audit(self.daaf, titre="Audit des achats", type_audit="INTERNE", date_debut=AUJ - timedelta(days=30))
        self.assertTrue(a.reference.startswith("AUD-"))
        r = services.creer_recommandation(self.daaf, a, libelle="Formaliser la mise en concurrence", criticite="HAUTE", direction=self.tech, responsable=self.chef, echeance=AUJ - timedelta(days=1))
        self.assertTrue(r.numero.startswith(a.reference))
        self.assertTrue(any("Recommandation échue" in x["titre"] for x in services.alertes_consolidees()))
        with self.assertRaises(ValidationError):
            services.suivre(r, self.chef, 50, "")
        services.suivre(r, self.chef, 40, "Procédure rédigée")
        self.assertEqual(r.statut, "EN_COURS")
        with self.assertRaises(ValidationError):
            services.verifier(r, self.daaf)  # pas encore déclarée mise en œuvre
        services.suivre(r, self.chef, 100, "Procédure diffusée")
        with self.assertRaises(ValidationError):
            services.verifier(r, self.chef)  # le responsable ne vérifie pas son propre travail
        with self.assertRaises(ValidationError):
            services.verifier(r, self.daaf, conforme=False)  # motif requis
        services.verifier(r, self.daaf, conforme=False, commentaire="Pas de preuve de diffusion")
        self.assertEqual((r.statut, r.avancement), ("EN_COURS", 90))
        services.suivre(r, self.chef, 100, "Accusés de réception joints")
        services.verifier(r, self.daaf)
        self.assertEqual(r.statut, "CLOSE")
        self.assertEqual(services.resume_audits()["taux_mise_en_oeuvre"], 100.0)
        r2 = services.creer_recommandation(self.daaf, a, libelle="Autre")
        with self.assertRaises(ValidationError):
            services.ne_pas_retenir(r2, self.daaf, "")
        services.ne_pas_retenir(r2, self.daaf, "Déjà couvert par la recommandation 1")

    def test_controles(self):
        self.assertEqual(PointControle.objects.count(), 14)
        self.assertEqual(len(services.controles_en_retard()), 14)  # jamais exécutés
        p = PointControle.objects.get(code="CI-DEP-02")
        e = services.executer_automatique(self.resp, p)
        self.assertEqual(e.resultat, "CONFORME")
        self.dossier(D("50000"), statut="PAYE", paye=D("60000"))
        e = services.executer_automatique(self.resp, p)
        self.assertEqual(e.resultat, "NON_CONFORME")
        manuel = PointControle.objects.get(code="CI-TRE-02")
        with self.assertRaises(ValidationError):
            services.executer_automatique(self.resp, manuel)
        with self.assertRaises(ValidationError):
            services.executer_controle(self.resp, manuel, "NON_CONFORME", "10/2026")  # constat requis
        e = services.executer_controle(self.resp, manuel, "NON_CONFORME", "10/2026", "Relevé d'octobre non rapproché", creer_reco=True, responsable=self.acdir, echeance=AUJ + timedelta(days=15))
        self.assertEqual((e.recommandation.criticite, e.recommandation.responsable), ("HAUTE", self.acdir))
        self.assertNotIn(manuel.pk, [x.pk for x, _ in services.controles_en_retard()])

    def test_rapport_periodique(self):
        with self.assertRaises(ValidationError):
            services.generer_rapport(self.resp, "PERSONNALISE", AUJ, AUJ - timedelta(days=1))
        r = services.generer_rapport(self.resp, "MENSUEL", reference=AUJ)
        self.assertEqual(r.du, AUJ.replace(day=1))
        self.assertTrue(r.fichier_pdf.read().startswith(b"%PDF"))
        self.assertTrue(r.fichier_xlsx.read().startswith(b"PK"))
        self.assertIn("indicateurs", r.indicateurs)
        t = services.generer_rapport(self.resp, "TRIMESTRIEL", reference=date(AUJ.year, 5, 10))
        self.assertEqual((t.du, t.au), (date(AUJ.year, 4, 1), date(AUJ.year, 6, 30)))


class ApiTests(Base):
    def test_droits_des_tableaux(self):
        self.assertEqual(self.as_(self.daaf).get(API + "tableaux/dg/").status_code, 200)
        self.assertEqual(self.as_(self.resp).get(API + "tableaux/dg/").status_code, 403)
        self.assertEqual(self.as_(self.resp).get(API + "tableaux/daaf/").status_code, 200)
        self.assertEqual(self.as_(self.acdir).get(API + "tableaux/ac/").status_code, 200)
        self.assertEqual(self.as_(self.chef).get(API + "tableaux/ac/").status_code, 403)
        self.assertEqual(self.as_(self.chef).get(API + "tableaux/direction/").data["direction"], "Direction technique test")
        self.assertEqual(self.as_(self.chef).get(API + f"tableaux/direction/?direction={self.rh.pk}").status_code, 403)
        self.assertEqual(self.as_(self.agent).get(API + "tableaux/direction/").status_code, 403)
        self.assertEqual(self.as_(self.resp).get(API + f"tableaux/direction/?direction={self.rh.pk}").status_code, 200)
        d = self.as_(self.chef).get(API + "droits/").data
        self.assertEqual((d["dg"], d["finance"], d["responsable"]), (False, False, True))

    def test_parcours_api(self):
        c = self.as_(self.resp)
        self.assertEqual(c.get(API + "indicateurs/").status_code, 200)
        self.assertEqual(c.get(API + "tendances/?mois=6").status_code, 200)
        self.assertEqual(c.get(API + "alertes/").status_code, 200)
        self.dossier(D("50000"), statut="PAYE", paye=D("60000"))
        an = c.get(API + "anomalies/").data["anomalies"]
        cle = [a for a in an if a["regle"] == "PAIEMENT_SUPERIEUR"][0]["cle"]
        self.assertEqual(c.post(API + "anomalies/", {"cle": cle, "decision": "CORRIGEE", "commentaire": "Trop-perçu récupéré"}, format="json").status_code, 200)
        self.assertEqual(len(c.get(API + "anomalies/?toutes=1").data["anomalies"]), len(an))
        r = c.post(API + "audits/", {"titre": "Audit de caisse", "type_audit": "INTERNE", "date_debut": str(AUJ)}, format="json")
        self.assertEqual(r.status_code, 201, r.content)
        r = c.post(API + "recommandations/", {"audit": r.data["id"], "libelle": "Arrêter la caisse chaque semaine", "responsable": self.chef.pk, "direction": self.tech.pk}, format="json")
        self.assertEqual(r.status_code, 201, r.content)
        rid = r.data["id"]
        # le responsable voit et suit sa recommandation, mais ne peut pas en créer
        c = self.as_(self.chef)
        self.assertEqual(len(c.get(API + "recommandations/").data["results"] if isinstance(c.get(API + "recommandations/").data, dict) else c.get(API + "recommandations/").data), 1)
        self.assertEqual(c.post(API + f"recommandations/{rid}/suivre/", {"avancement": 100, "commentaire": "Fait"}, format="multipart").data["statut"], "MISE_EN_OEUVRE")
        self.assertEqual(c.post(API + "recommandations/", {"libelle": "x"}, format="json").status_code, 403)
        self.assertEqual(c.post(API + f"recommandations/{rid}/verifier/", {}, format="json").status_code, 403)
        self.assertEqual(self.as_(self.agent).get(API + "recommandations/").data.get("results", []) if isinstance(self.as_(self.agent).get(API + "recommandations/").data, dict) else [], [])
        c = self.as_(self.daaf)
        self.assertEqual(c.post(API + f"recommandations/{rid}/verifier/", {"conforme": True}, format="json").data["statut"], "CLOSE")
        p = PointControle.objects.get(code="CI-DEP-01")
        self.assertEqual(c.post(API + f"controles/{p.pk}/automatique/").data["resultat"], "CONFORME")
        self.assertEqual(len(c.get(API + "controles/en_retard/").data), 13)
        with override_settings(MEDIA_ROOT=MEDIA):
            r = c.post(API + "rapports/generer/", {"type_rapport": "ANNUEL", "reference": str(AUJ)}, format="json")
            self.assertEqual(r.status_code, 201, r.content)
            self.assertTrue(c.get(API + f"rapports/{r.data['id']}/telecharger/?fmt=pdf").content.startswith(b"%PDF"))
            self.assertTrue(c.get(API + f"rapports/{r.data['id']}/telecharger/?fmt=xlsx").content.startswith(b"PK"))
        self.assertTrue(c.get(API + "export/?fmt=pdf").content.startswith(b"%PDF"))
        self.assertTrue(c.get(API + "export/?fmt=xlsx").content.startswith(b"PK"))
        self.assertEqual(self.as_(self.acdir).post(API + "rapports/generer/", {"type_rapport": "MENSUEL"}, format="json").status_code, 403)
        self.assertEqual(Audit.objects.count(), 1)
        self.assertEqual(RapportPeriodique.objects.count(), 1)
        self.assertEqual(Recommandation.objects.get(pk=rid).statut, "CLOSE")
