from decimal import Decimal

from django.core.files.uploadedfile import SimpleUploadedFile
from django.core.management import call_command
from django.test import TestCase
from rest_framework.exceptions import ValidationError
from rest_framework.test import APIClient

from budget.models import LigneBudgetaire, MouvementExecution
from comptabilite_ecritures.models import CompteComptable
from core.models import Direction
from expenses.models import DossierDepense
from referentiels.models import ExerciceBudgetaire
from workflow import engine
from workflow.models import JournalOperation
from workflow.tests import creer

from . import services
from .models import AgentPaie, AvancePersonnel, EffectifBudgetaire, LignePaie

API = "/api/finance/personnel/"
D = Decimal

CSV_LARGE = (
    "matricule;nom;direction;emploi;SB;IND_LOG;PRIME_REND;HS;CH_PAT;RET_SAL;RET_AVANCE\n"
    "M001;KONE Awa;Direction technique test;Ingénieur;500 000;100 000;50 000;0;98 000;60 000;0\n"
    "M002;TRAORE Ali;Direction technique test;Technicien;300 000;60000;0;25 000;55 300;30 000;0\n"
    "M003;YAO Marc;Direction RH test;Assistant;250 000,00;50 000;0;0;45 000;20 000;0\n"
)


def fichier(contenu=CSV_LARGE, nom="paie.csv"):
    return SimpleUploadedFile(nom, contenu.encode("utf-8"), content_type="text/csv")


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
        cls.agent = creer("agent", "AGENT", cls.tech)
        cls.ex = ExerciceBudgetaire.objects.get(est_courant=True)

    def setUp(self):
        self.c = APIClient()

    def as_(self, u):
        self.c.force_authenticate(u)
        return self.c

    def periode(self, mois=1, contenu=CSV_LARGE, valider=False):
        p = services.importer_paie(self.resp, self.ex, mois, fichier(contenu))
        if valider:
            services.valider_periode(p, self.daaf)
        return p


class ImportTests(Base):
    def test_import_format_large(self):
        p = self.periode()
        self.assertEqual((p.rapport_import["agents"], len(p.rapport_import["nouveaux_agents"]), p.rapport_import["erreurs"]), (3, 3, []))
        # masse = brut (SB + indemnités + primes + HS) + charges patronales ; les retenues n'en font pas partie
        self.assertEqual(services.masse_periode(p), D("1533300.00"))
        a = AgentPaie.objects.get(matricule="M003")
        self.assertEqual((a.direction, a.salaire_base, a.emploi), (self.rh, D("250000.00"), "Assistant"))
        self.assertEqual(services.masse_periode(p, self.rh), D("345000.00"))
        with self.assertRaises(ValidationError):
            services.importer_paie(self.resp, self.ex, 1, fichier())  # déjà importée, sans « remplacer »
        p2 = services.importer_paie(self.resp, self.ex, 1, fichier(), remplacer=True)
        self.assertEqual(p2.pk, p.pk)
        self.assertEqual(LignePaie.objects.filter(periode=p).count(), 14)  # pas de doublon (montants nuls ignorés)

    def test_import_format_long_et_erreurs(self):
        services.importer_paie(self.resp, self.ex, 1, fichier())
        contenu = "matricule;rubrique;montant\nM001;SB;510000\nM001;CH_PAT;99 960\nM001;INCONNUE;5\nM002;SB;abc\nM999;SB;100000\n"
        p = services.importer_paie(self.resp, self.ex, 2, fichier(contenu), creer_agents=False)
        self.assertEqual(len(p.rapport_import["erreurs"]), 3)  # rubrique inconnue, montant illisible, matricule inconnu
        self.assertEqual(services.masse_periode(p), D("609960.00"))
        with self.assertRaises(ValidationError):
            services.importer_paie(self.resp, self.ex, 13, fichier())
        with self.assertRaises(ValidationError):
            services.importer_paie(self.resp, self.ex, 3, fichier("matricule;nom\nM1;X\n"))  # aucune rubrique

    def test_montants(self):
        self.assertEqual(services.montant("1 234 567,50"), D("1234567.50"))
        self.assertEqual(services.montant("1,234,567.50"), D("1234567.50"))
        self.assertEqual(services.montant("1.234.567,5"), D("1234567.5"))
        with self.assertRaises(ValueError):
            services.montant("douze")


class ValidationImputationTests(Base):
    def test_validation_et_imputation_budgetaire(self):
        compte = CompteComptable.objects.get(numero="661")
        ligne = LigneBudgetaire.objects.create(exercice=self.ex, libelle="Salaires technique", direction=self.tech, compte=compte)
        p = self.periode()
        with self.assertRaises(ValidationError):
            services.imputer_budget(p, self.daaf)  # pas encore validée
        with self.assertRaises(ValidationError):
            services.valider_periode(p, self.resp)  # réservé à la DAAF
        services.valider_periode(p, self.daaf)
        with self.assertRaises(ValidationError):
            services.importer_paie(self.resp, self.ex, 1, fichier(), remplacer=True)  # validée : plus réimportable
        services.imputer_budget(p, self.daaf)
        p.refresh_from_db()
        mv = MouvementExecution.objects.filter(ligne=ligne)
        self.assertEqual(sorted(mv.values_list("type_mouvement", flat=True)), ["ENGAGEMENT", "LIQUIDATION"])
        self.assertEqual(mv.first().montant, D("1188300.00"))
        self.assertEqual(p.imputation["non_imputes"][0]["direction"], "Direction RH test")  # pas de ligne de personnel
        self.assertEqual(len(p.imputation["depassements"]), 1)  # ligne sans crédit
        titres = [a["titre"] for a in services.alertes(self.ex)]
        self.assertTrue(any("non imputée" in t for t in titres) and any("dépassés" in t for t in titres))
        with self.assertRaises(ValidationError):
            services.imputer_budget(p, self.daaf)

    def test_separation_des_taches(self):
        p = services.importer_paie(self.daaf, self.ex, 1, fichier())
        with self.assertRaises(ValidationError):
            services.valider_periode(p, self.daaf)  # importée et validée par la même personne


class AvancesTests(Base):
    def test_avance_autorisee_puis_remboursee(self):
        self.periode(1, valider=True)
        a = AgentPaie.objects.get(matricule="M001")
        with self.assertRaises(ValidationError):
            services.demander_avance(self.daaf, a, 100000, "Frais médicaux")  # la DAAF ne saisit pas
        av = services.demander_avance(self.resp, a, 150000, "Frais médicaux", 3)
        with self.assertRaises(ValidationError):
            services.demander_avance(self.resp, a, 10000, "Autre")  # une avance déjà en validation
        engine.decider(av.instance_validation, self.daaf, "APPROUVE")
        av.refresh_from_db()
        self.assertEqual(av.statut, "AUTORISEE")
        self.assertEqual(services.situation_avances(a)[av.pk]["echeance"], D("50000.00"))
        rembourse = CSV_LARGE.replace("M001;KONE Awa;Direction technique test;Ingénieur;500 000;100 000;50 000;0;98 000;60 000;0", "M001;KONE Awa;Direction technique test;Ingénieur;500 000;100 000;50 000;0;98 000;60 000;50000")
        self.periode(2, rembourse, valider=True)
        self.assertEqual(services.situation_avances(a)[av.pk]["reste"], D("100000.00"))
        self.periode(3, rembourse.replace(";50000\n", ";100000\n"), valider=True)
        av.refresh_from_db()
        self.assertEqual(av.statut, "SOLDEE")

    def test_plafond_parametre(self):
        from referentiels.models import Parametre

        self.periode(1)
        a = AgentPaie.objects.get(matricule="M002")
        Parametre.objects.filter(cle="paie_plafond_avance_pct").update(valeur="50")
        with self.assertRaises(ValidationError):
            services.demander_avance(self.resp, a, 200000, "Trop")  # > 50 % de 300 000
        services.demander_avance(self.resp, a, 150000, "Rentrée scolaire")


class EtatsTests(Base):
    def test_synthese_effectifs_missions(self):
        self.periode(1, valider=True)
        self.periode(2)
        s = services.synthese(self.ex)
        self.assertEqual((s["mois_importes"], s["natures"]["HEURES_SUP"], s["masse"]), (2, D("50000.00"), D("3066600.00")))
        self.assertEqual([m["effectif"] for m in s["mensuel"]], [3, 3])
        EffectifBudgetaire.objects.create(exercice=self.ex, direction=self.tech, emploi="Ingénieur", effectif=2, cout_mensuel_moyen=D("700000"))
        EffectifBudgetaire.objects.create(exercice=self.ex, direction=self.tech, emploi="Technicien", effectif=0)
        e = services.effectifs(self.ex)
        par = {(l["direction"], l["emploi"].lower()): l for l in e["lignes"]}
        self.assertEqual(par[("Direction technique test", "ingénieur")]["ecart"], -1)
        self.assertEqual(par[("Direction RH test", "assistant")]["budgete"], 0)  # agent hors effectif budgété
        self.assertEqual(e["cout_annuel_budgete"], D("16800000"))
        DossierDepense.objects.create(exercice=self.ex, direction=self.tech, demandeur=self.agent, type_depense="MISSION", objet="Mission Bouaké", montant_estime=200000,
                                      montant_engage=200000, montant_paye=180000, statut="PAYE")
        m = services.missions(self.ex)
        self.assertEqual((m["engage"], m["paye"]), (D("200000"), D("180000")))

    def test_simulation(self):
        self.periode(1, valider=True)
        base = services.simuler(self.ex, {})
        self.assertEqual(base["mensuel"][0]["nature"], "REEL")
        self.assertEqual(base["mensuel"][1]["montant"], D("1533300.00"))  # projection = dernière paie
        self.assertEqual(base["total"], D("1533300.00") * 12)
        hyp = {"augmentation_pct": 10, "mois_augmentation": 7, "departs": [{"matricule": "M003", "mois": 10}],
               "recrutements": [{"direction": self.tech.pk, "emploi": "Ingénieur", "nombre": 2, "cout_mensuel": 650000, "mois_debut": 11}], "mesures": [{"libelle": "Prime de fin d'année", "mois": 12, "montant": 500000}]}
        r = services.simuler(self.ex, hyp)
        self.assertEqual(r["mensuel"][6]["montant"], q := D("1686630.00"))  # juillet : +10 %
        self.assertEqual(r["mensuel"][9]["montant"], q - D("379500.00"))  # octobre : départ de M003 (345 000 x 1,1)
        self.assertEqual(r["mensuel"][11]["montant"], q - D("379500.00") + D("1300000") + D("500000"))
        s = services.enregistrer_simulation(self.resp, self.ex, "Budget 2027 - hypothèse haute", hyp)
        with self.assertRaises(ValidationError):
            services.retenir_simulation(s, self.resp)
        services.retenir_simulation(s, self.daaf)
        self.assertEqual(services.dashboard(self.ex)["prevision"]["libelle"], "Budget 2027 - hypothèse haute")


class ApiTests(Base):
    def test_droits_et_parcours(self):
        self.assertEqual(self.as_(self.agent).get(API + "dashboard/").status_code, 403)
        c = self.as_(self.resp)
        r = c.post(API + "periodes/importer/", {"fichier": fichier(), "mois": 1, "exercice": self.ex.pk}, format="multipart")
        self.assertEqual(r.status_code, 201, r.content)
        pid = r.data["id"]
        self.assertEqual(r.data["libelle"].split()[0], "Janvier")
        self.assertEqual(c.post(API + f"periodes/{pid}/valider/").status_code, 400)  # même personne / pas DAAF
        self.assertEqual(self.as_(self.daaf).post(API + f"periodes/{pid}/valider/").data["statut"], "VALIDEE")
        # l'Agence comptable voit les agrégats mais pas les montants individuels
        c = self.as_(self.acdir)
        self.assertEqual(c.get(API + "dashboard/").status_code, 200)
        self.assertEqual(c.get(API + "etats/masse/").status_code, 200)
        self.assertEqual(c.get(API + "agents/").status_code, 403)
        self.assertEqual(c.get(API + f"periodes/{pid}/agents/").status_code, 403)
        c = self.as_(self.resp)
        n = JournalOperation.objects.filter(action="VIEW").count()
        rows = c.get(API + f"periodes/{pid}/agents/").data
        self.assertEqual(len(rows), 3)
        self.assertEqual(JournalOperation.objects.filter(action="VIEW").count(), n + 1)  # consultation journalisée
        self.assertTrue(c.get(API + f"periodes/{pid}/agents/?fmt=xlsx").content.startswith(b"PK"))
        self.assertTrue(c.get(API + "etats/masse/?fmt=xlsx").content.startswith(b"PK"))
        self.assertTrue(c.get(API + "modele-import/").content.startswith(b"PK"))
        r = c.post(API + "simulations/calculer/", {"exercice": self.ex.pk, "hypotheses": {"augmentation_pct": 5}}, format="json")
        self.assertEqual(r.status_code, 200)
        self.assertEqual(len(r.data["mensuel"]), 12)
        a = AgentPaie.objects.get(matricule="M002")
        r = c.post(API + "avances/demander/", {"agent": a.pk, "montant": 100000, "motif": "Urgence", "nombre_echeances": 2}, format="json")
        self.assertEqual(r.status_code, 201, r.content)
        d = c.get(API + "dashboard/").data
        self.assertEqual((d["avances"]["en_validation"], d["mois_importes"]), (1, 1))
        self.assertEqual(c.get(API + "etats/effectifs/").status_code, 200)
        self.assertEqual(c.get(API + "etats/missions/").status_code, 200)
        self.assertEqual(AvancePersonnel.objects.count(), 1)
