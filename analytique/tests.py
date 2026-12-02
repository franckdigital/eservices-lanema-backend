from datetime import date, timedelta
from decimal import Decimal

from django.core.files.uploadedfile import SimpleUploadedFile
from django.core.management import call_command
from django.test import TestCase, override_settings
from django.utils import timezone
from rest_framework.exceptions import ValidationError
from rest_framework.test import APIClient

from core.models import Direction
from expenses.models import DossierDepense, PieceDossier
from referentiels.models import ExerciceBudgetaire, Tiers
from revenue.models import Devis, LigneDevis, Prestation, Tarif, TitreRecette
from workflow.tests import creer

from . import services
from .models import CentreCout, ComposantCout, Convention, CoutStandard, LigneBudgetProjet, PartenaireFinancier, TrancheFinancement

API = "/api/finance/analytique/"
AUJ = timezone.localdate()
D = Decimal
MEDIA = __import__("tempfile").mkdtemp()


def rows(r):
    return r.data["results"] if isinstance(r.data, dict) and "results" in r.data else r.data


class Base(TestCase):
    @classmethod
    def setUpTestData(cls):
        call_command("setup_daaf_lot1", "--sans-tiers", verbosity=0)
        cls.sf = Direction.objects.get(nom="DAAF — Service financier")
        cls.tech = Direction.objects.create(nom="Direction technique test")
        cls.metro = Direction.objects.create(nom="Direction métrologie test")
        services.seed_centres()
        cls.resp = creer("resp", "CHEF_SERVICE", cls.sf)
        cls.chef = creer("chef", "DIRECTEUR", cls.tech)
        cls.agent = creer("agent", "AGENT", cls.tech)
        cls.ex = ExerciceBudgetaire.objects.get(est_courant=True)
        cls.c_tech = CentreCout.objects.get(direction=cls.tech, centre_defaut=True)
        cls.c_metro = CentreCout.objects.get(direction=cls.metro, centre_defaut=True)
        cls.c_sf = CentreCout.objects.get(direction=cls.sf, centre_defaut=True)
        cls.fourn = Tiers.objects.create(raison_sociale="Fournisseur analytique", type_tiers="FOURNISSEUR")
        cls.client_ = Tiers.objects.create(raison_sociale="Client analytique", type_tiers="CLIENT")
        cls.bailleur = PartenaireFinancier.objects.create(nom="Bailleur test", type_partenaire="BAILLEUR")

    def setUp(self):
        self.c = APIClient()

    def as_(self, u):
        self.c.force_authenticate(u)
        return self.c

    def dossier(self, montant, direction=None, statut="LIQUIDE", paye=None, objet="Dépense test", jour=None):
        return DossierDepense.objects.create(exercice=self.ex, direction=direction or self.tech, demandeur=self.agent, type_depense="ACHAT", objet=objet, montant_estime=montant,
                                             montant_engage=montant, montant_liquide=montant, montant_paye=paye, statut=statut, fournisseur=self.fourn, engage_le=jour or AUJ)

    def projet(self, **kw):
        kw.setdefault("intitule", "Projet de recherche sur les sols")
        return services.creer_projet(self.resp, direction=self.tech, date_debut=AUJ - timedelta(days=200), date_fin=AUJ + timedelta(days=300), responsable=self.chef, **kw)


class ProjetsTests(Base):
    def test_projet_conventions_tranches(self):
        p = self.projet()
        self.assertTrue(p.code.startswith("PRJ-"))
        self.assertEqual((p.centre.type_centre, p.centre.direction), ("PROJET", self.tech))
        with self.assertRaises(ValidationError):
            services.creer_projet(self.resp, intitule="X", direction=self.tech, date_debut=AUJ, date_fin=AUJ - timedelta(days=1))
        c = Convention.objects.create(projet=p, partenaire=self.bailleur, reference="CONV-01", date_signature=AUJ - timedelta(days=200), montant=D("10000000"), taux_frais_gestion=D("7"))
        t1 = TrancheFinancement.objects.create(convention=c, numero=1, montant_prevu=D("6000000"), date_prevue=AUJ - timedelta(days=150))
        TrancheFinancement.objects.create(convention=c, numero=2, montant_prevu=D("4000000"), date_prevue=AUJ - timedelta(days=5))
        with self.assertRaises(ValidationError):
            services.verifier_tranches(c, 1)  # 10 000 001 > 10 000 000
        services.appeler_tranche(t1)
        with self.assertRaises(ValidationError):
            services.appeler_tranche(t1)
        services.recevoir_tranche(t1, D("6000000"))
        r = services.rapport_projet(p)
        self.assertEqual((r["financement"], r["recu"], r["a_recevoir"]), (D("10000000"), D("6000000"), D("4000000")))
        self.assertTrue(any("Tranche 2" in a["titre"] for a in r["alertes"]))

    def test_affectation_eligibilite_et_rapport(self):
        p = self.projet()
        l_eq = LigneBudgetProjet.objects.create(projet=p, categorie="EQUIPEMENT", libelle="Matériel de terrain", montant_prevu=D("1000000"))
        l_mi = LigneBudgetProjet.objects.create(projet=p, categorie="MISSIONS", libelle="Missions", montant_prevu=D("500000"))
        d1 = self.dossier(D("800000"), paye=D("800000"))
        d2 = self.dossier(D("600000"), objet="Mission partagée")
        with self.assertRaises(ValidationError):
            services.affecter_depense(self.resp, d1, [{"projet": p, "ligne_projet": l_eq, "pourcentage": 90}])  # total 90 %
        with self.assertRaises(ValidationError):
            services.affecter_depense(self.resp, d1, [{"projet": p, "pourcentage": 100, "eligible": False}])  # motif manquant
        services.affecter_depense(self.resp, d1, [{"projet": p, "ligne_projet": l_eq, "pourcentage": 100}])
        services.affecter_depense(self.resp, d2, [{"projet": p, "ligne_projet": l_mi, "pourcentage": 50}, {"centre": self.c_tech, "pourcentage": 50}])
        autre = services.creer_projet(self.resp, intitule="Autre", direction=self.tech, date_debut=AUJ, date_fin=AUJ + timedelta(days=10))
        with self.assertRaises(ValidationError):
            services.affecter_depense(self.resp, d2, [{"projet": autre, "ligne_projet": l_mi, "pourcentage": 100}])  # ligne d'un autre projet
        vieux = self.dossier(D("100000"), objet="Ancienne", jour=AUJ - timedelta(days=400))
        affs = services.affecter_depense(self.resp, vieux, [{"projet": p, "ligne_projet": l_eq, "pourcentage": 100}])
        self.assertFalse(affs[0].eligible)  # hors période : inéligible d'office
        self.assertIn("Hors période", affs[0].motif_ineligibilite)
        PieceDossier.objects.create(dossier=d1, type_piece="FACTURE", fichier=SimpleUploadedFile("f.pdf", b"%PDF"))
        r = services.rapport_projet(p)
        lignes = {l["libelle"]: l for l in r["lignes"]}
        self.assertEqual((lignes["Matériel de terrain"]["engage"], lignes["Missions"]["engage"]), (D("900000.00"), D("300000.00")))
        self.assertEqual((r["engage"], r["paye"], r["eligibles"], r["non_eligibles"]), (D("1200000.00"), D("800000.00"), D("1100000.00"), D("100000.00")))
        self.assertEqual(r["non_justifiees"], 2)  # d2 et l'ancienne n'ont pas de facture
        self.assertEqual(r["taux_execution"], 80.0)


class AnalytiqueTests(Base):
    def test_charges_recettes_et_repartition(self):
        from inventory import services as stock
        from inventory.models import CategorieStock

        d1 = self.dossier(D("1000000"))  # centre par défaut de la direction technique
        d2 = self.dossier(D("400000"), direction=self.metro)
        services.affecter_depense(self.resp, d2, [{"centre": self.c_metro, "pourcentage": 75}, {"centre": self.c_tech, "pourcentage": 25}])
        self.dossier(D("200000"), direction=self.sf)  # charge de support
        stocke = self.dossier(D("300000"), objet="Achat entré en stock")
        art = stock.creer_article(designation="Gants", categorie=CategorieStock.objects.get(code="CONSO"), prix_reference=D("1000"))
        mag = stock.Magasin.objects.get(code="MAG-CENTRAL")
        bon = stock.creer_bon_entree(self.resp, mag, [{"article": art, "quantite": 300, "cout_unitaire": 1000}], origine="DON", dossier_depense=stocke)
        stock.valider_bon_entree(bon, self.resp)
        stock.sortir(mag, art, 50, AUJ, ("T", 1, "T"), self.resp, direction=self.metro)
        ch = services.charges_par_centre(self.ex)
        self.assertEqual(ch[self.c_tech.pk]["DEPENSES"], D("1100000.00"))  # 1 000 000 + 25 % de 400 000 ; l'achat stocké est exclu
        self.assertEqual((ch[self.c_metro.pk]["DEPENSES"], ch[self.c_metro.pk]["CONSOMMATIONS"]), (D("300000.00"), D("50000.00")))
        prest = Prestation.objects.create(libelle="Étalonnage de balance", direction=self.metro)
        TitreRecette.objects.create(exercice=self.ex, tiers=self.client_, direction=self.metro, libelle="Étalonnages", montant_ht=D("900000"), montant_ttc=D("1062000"), statut="EMIS", prestation=prest)
        TitreRecette.objects.create(exercice=self.ex, tiers=self.client_, direction=self.tech, libelle="Brouillon", montant_ht=D("5000000"), montant_ttc=D("5000000"), statut="BROUILLON")
        self.assertEqual(services.recettes_par_centre(self.ex)[self.c_metro.pk], D("900000"))
        # clés : le Service financier se répartit 60 / 40
        with self.assertRaises(ValidationError):
            services.definir_cles(self.c_tech, [{"centre_cible": self.c_metro, "pourcentage": D("100")}])  # centre principal
        with self.assertRaises(ValidationError):
            services.definir_cles(self.c_sf, [{"centre_cible": self.c_tech, "pourcentage": D("60")}])  # total 60 %
        services.definir_cles(self.c_sf, [{"centre_cible": self.c_tech, "pourcentage": D("60")}, {"centre_cible": self.c_metro, "pourcentage": D("40")}])
        r = services.resultat_analytique(self.ex)
        par = {c["id"]: c for c in r["centres"]}
        self.assertEqual((par[self.c_tech.pk]["charges_recues"], par[self.c_metro.pk]["charges_recues"]), (D("120000.00"), D("80000.00")))
        m = par[self.c_metro.pk]
        self.assertEqual((m["recettes"], m["charges_directes"], m["contribution"], m["cout_complet"], m["resultat"]), (D("900000"), D("350000.00"), D("550000.00"), D("430000.00"), D("470000.00")))
        self.assertEqual(r["support_non_reparti"], D("0"))
        total_direct = sum((c["charges_directes"] for c in r["centres"]), D("0"))
        self.assertEqual(r["total_cout_complet"], total_direct)  # la répartition conserve le total des charges

    def test_cout_standard_et_marge(self):
        from assets import services as pat
        from assets.models import CategorieImmobilisation
        from inventory import services as stock
        from inventory.models import CategorieStock

        prest = Prestation.objects.create(libelle="Analyse granulométrique", direction=self.tech)
        Tarif.objects.create(prestation=prest, date_effet=AUJ - timedelta(days=30), montant_ht=D("60000"))
        cs = CoutStandard.objects.create(prestation=prest, exercice=self.ex, centre=self.c_tech, taux_frais_generaux=D("10"))
        ComposantCout.objects.create(cout=cs, type_composant="MAIN_OEUVRE", libelle="Technicien", quantite=D("2"), cout_unitaire=D("5000"))
        art = stock.creer_article(designation="Tamis jetable", categorie=CategorieStock.objects.get(code="CONSO"), prix_reference=D("1500"))
        ComposantCout.objects.create(cout=cs, type_composant="CONSOMMABLE", libelle="Tamis", quantite=D("2"), article=art)  # pas de stock : prix de référence
        imm = pat.creer_immobilisation(self.resp, designation="Tamiseuse", categorie=CategorieImmobilisation.objects.get(code="LABO"), date_acquisition=date(self.ex.date_debut.year, 1, 1),
                                       valeur_acquisition=D("3650000"), duree_ans=1, direction=self.tech)
        ComposantCout.objects.create(cout=cs, type_composant="EQUIPEMENT", libelle="Tamiseuse", quantite=D("1"), immobilisation=imm, utilisations_annuelles=365)
        a = services.analyse_prestation(cs)
        compo = {c["type"]: c for c in a["composants"]}
        self.assertEqual((compo["MAIN_OEUVRE"]["montant"], compo["CONSOMMABLE"]["montant"], compo["EQUIPEMENT"]["cout_unitaire"]), (D("10000.00"), D("3000.00"), D("10000.00")))
        self.assertEqual((a["couts_directs"], a["frais_generaux"], a["cout_unitaire"]), (D("23000.00"), D("2300.00"), D("25300.00")))
        self.assertEqual((a["tarif"], a["marge_unitaire"], a["taux_marge"]), (D("60000.00"), D("34700.00"), 57.8))
        dv = Devis.objects.create(exercice=self.ex, tiers=self.client_, direction=self.tech, objet="Analyses", statut="ACCEPTE")
        LigneDevis.objects.create(devis=dv, prestation=prest, libelle="Analyse", quantite=D("10"), prix_unitaire_ht=D("60000"))
        TitreRecette.objects.create(exercice=self.ex, tiers=self.client_, direction=self.tech, libelle="Analyses", montant_ht=D("600000"), montant_ttc=D("600000"), statut="PRIS_EN_CHARGE", prestation=prest)
        a = services.analyse_prestation(cs)
        self.assertEqual((a["volume"], a["recettes"], a["contribution_estimee"]), (D("10.00"), D("600000.00"), D("347000.00")))


@override_settings(MEDIA_ROOT=MEDIA)
class ApiTests(Base):
    def test_droits_et_parcours(self):
        self.assertEqual(self.as_(self.agent).get(API + "dashboard/").status_code, 403)
        c = self.as_(self.resp)
        r = c.post(API + "projets/", {"intitule": "Projet API", "direction": self.tech.pk, "date_debut": str(AUJ - timedelta(days=10)), "date_fin": str(AUJ + timedelta(days=100)),
                                     "responsable": self.chef.pk, "statut": "EN_COURS"}, format="json")
        self.assertEqual(r.status_code, 201, r.content)
        pid = r.data["id"]
        r = c.post(API + "conventions/", {"projet": pid, "partenaire": self.bailleur.pk, "reference": "C-API", "date_signature": str(AUJ), "montant": 5000000}, format="json")
        self.assertEqual(r.status_code, 201, r.content)
        cid = r.data["id"]
        r = c.post(API + "tranches/", {"convention": cid, "montant_prevu": 3000000}, format="json")
        self.assertEqual((r.status_code, r.data["numero"]), (201, 1))
        self.assertEqual(c.post(API + "tranches/", {"convention": cid, "montant_prevu": 2500000}, format="json").status_code, 400)
        self.assertEqual(c.post(API + f"tranches/{r.data['id']}/recevoir/", {"montant_recu": 3000000}, format="json").data["statut"], "RECUE")
        ligne = c.post(API + "lignes-budget/", {"projet": pid, "categorie": "FONCTIONNEMENT", "libelle": "Consommables", "montant_prevu": 2000000}, format="json").data["id"]
        d = self.dossier(D("500000"))
        r = c.post(API + "affectations/", {"dossier": d.pk, "repartitions": [{"projet": pid, "ligne_projet": ligne, "pourcentage": 100}]}, format="json")
        self.assertEqual(r.status_code, 200, r.content)
        self.assertEqual(len(c.get(API + f"affectations/?dossier={d.pk}").data), 1)
        self.assertEqual(len(c.get(API + "affectations/?a_affecter=1").data), 0)
        rap = c.get(API + f"projets/{pid}/rapport/").data
        self.assertEqual((rap["recu"], rap["engage"]), (D("3000000.00"), D("500000.00")))
        self.assertTrue(c.get(API + f"projets/{pid}/rapport/?fmt=pdf").content.startswith(b"%PDF"))
        self.assertTrue(c.get(API + f"projets/{pid}/rapport/?fmt=xlsx").content.startswith(b"PK"))
        self.assertEqual(c.post(API + f"projets/{pid}/pieces/", {"fichier": SimpleUploadedFile("conv.pdf", b"%PDF"), "type_piece": "CONVENTION"}, format="multipart").status_code, 201)
        # le responsable du projet le consulte, mais ne voit pas les autres ni l'analytique
        c = self.as_(self.chef)
        self.assertEqual(len(rows(c.get(API + "projets/"))), 1)
        self.assertEqual(c.get(API + f"projets/{pid}/rapport/").status_code, 200)
        self.assertEqual(c.post(API + "projets/", {}, format="json").status_code, 403)
        self.assertEqual(c.get(API + "resultat/").status_code, 403)
        c = self.as_(self.resp)
        self.assertEqual(c.get(API + "resultat/").status_code, 200)
        self.assertTrue(c.get(API + "resultat/?fmt=xlsx").content.startswith(b"PK"))
        self.assertEqual(c.get(API + "dashboard/").data["projets"]["en_cours"], 1)
        r = c.post(API + f"centres/{self.c_sf.pk}/cles/", {"cles": [{"centre_cible": self.c_tech.pk, "pourcentage": 100, "base": "Effectifs"}]}, format="json")
        self.assertEqual((r.status_code, len(r.data["cles"])), (200, 1))
        self.assertEqual(c.post(API + "centres-par-defaut/").data["crees"], 0)
