from datetime import timedelta
from decimal import Decimal

from django.core.management import call_command
from django.db.models import Sum
from django.test import TestCase
from django.utils import timezone
from rest_framework.exceptions import ValidationError
from rest_framework.test import APIClient

from core.models import Direction
from expenses.models import DossierDepense
from referentiels.models import Parametre, Tiers
from workflow.tests import creer

from . import services
from .models import ArticleStock, CategorieStock, DemandeAppro, LotStock, Magasin, MouvementStock, NiveauStock

API = "/api/finance/stocks/"
AUJ = timezone.localdate()
D = Decimal


def rows(r):
    return r.data["results"] if isinstance(r.data, dict) and "results" in r.data else r.data


class Base(TestCase):
    @classmethod
    def setUpTestData(cls):
        call_command("setup_daaf_lot1", "--sans-tiers", verbosity=0)
        cls.daaf_dir = Direction.objects.get(nom="Direction Administrative et Financière - DAAF")
        cls.sf = Direction.objects.get(nom="DAAF — Service financier")
        cls.tech = Direction.objects.create(nom="Direction technique test")
        cls.rh = Direction.objects.create(nom="Direction RH test")
        cls.resp = creer("resp", "CHEF_SERVICE", cls.sf)  # encadrement du pôle financier
        cls.mag1 = creer("mag1", "AGENT", cls.sf)  # magasinier
        cls.mag2 = creer("mag2", "AGENT", cls.sf)  # second magasinier
        cls.chef = creer("chef", "DIRECTEUR", cls.tech)
        cls.agent = creer("agent", "AGENT", cls.tech)
        cls.central = Magasin.objects.get(code="MAG-CENTRAL")
        cls.labo = Magasin.objects.get(code="MAG-LABO")
        cls.central.agents.add(cls.mag1, cls.mag2)
        cls.labo.agents.add(cls.mag2)
        cls.fourn = Tiers.objects.create(raison_sociale="Papeterie Test", type_tiers="FOURNISSEUR")
        cat_f, cat_r = CategorieStock.objects.get(code="FOURN"), CategorieStock.objects.get(code="REACT")
        cls.papier = services.creer_article(designation="Ramette A4", categorie=cat_f, unite="Ramette", prix_reference=D("3000"), seuil_reappro=D("20"), stock_minimum=D("5"), quantite_reappro=D("100"))
        cls.reactif = services.creer_article(designation="Acide nitrique 65 %", categorie=cat_r, unite="Litre", prix_reference=D("25000"), seuil_reappro=D("4"))

    def setUp(self):
        self.c = APIClient()

    def as_(self, u):
        self.c.force_authenticate(u)
        return self.c

    def entree(self, article, qte, cout, magasin=None, lot="", per=None, jour=None):
        return services.entrer(magasin or self.central, article, qte, cout, jour or AUJ, ("TEST", 1, "T"), self.mag1, lot, per)

    def niveau(self, article=None, magasin=None):
        return NiveauStock.objects.get(magasin=magasin or self.central, article=article or self.papier)


class ValorisationTests(Base):
    def test_cmup_et_sortie_exacte(self):
        self.entree(self.papier, 100, 3000)
        self.entree(self.papier, 100, 3400)
        n = self.niveau()
        self.assertEqual((n.quantite, n.valeur, n.cout_moyen), (D("200"), D("640000.00"), D("3200")))
        valeur, _ = services.sortir(self.central, self.papier, 50, AUJ, ("TEST", 1, "T"), self.mag1, direction=self.tech)
        self.assertEqual(valeur, D("160000.00"))  # 50 x CMUP 3 200
        self.assertEqual(self.niveau().cout_moyen, D("3200"))
        # sortie du solde : la valeur résiduelle part exactement (pas d'écart d'arrondi)
        valeur, _ = services.sortir(self.central, self.papier, 150, AUJ, ("TEST", 1, "T"), self.mag1, direction=self.tech)
        n = self.niveau()
        self.assertEqual((n.quantite, n.valeur), (D("0"), D("0")))
        with self.assertRaises(ValidationError):
            services.sortir(self.central, self.papier, 1, AUJ, ("TEST", 1, "T"), self.mag1)
        dernier = MouvementStock.objects.filter(article=self.papier).first()
        self.assertEqual((dernier.sens, dernier.quantite_apres, dernier.valeur_apres), (-1, D("0"), D("0")))

    def test_etat_de_stock_a_une_date_passee(self):
        hier = AUJ - timedelta(days=5)
        self.entree(self.papier, 100, 3000, jour=hier - timedelta(days=5))
        services.sortir(self.central, self.papier, 40, hier, ("TEST", 1, "T"), self.mag1, direction=self.tech)
        actuel = {r["article"]: r for r in services.etat_stock()}
        self.assertEqual(actuel[self.papier.pk]["quantite"], D("60"))
        avant = {r["article"]: r for r in services.etat_stock(hier - timedelta(days=2))}
        self.assertEqual((avant[self.papier.pk]["quantite"], avant[self.papier.pk]["valeur"]), (D("100"), D("300000.00")))
        apres = {r["article"]: r for r in services.etat_stock(hier)}
        self.assertEqual(apres[self.papier.pk]["valeur"], D("180000.00"))


class LotsTests(Base):
    def test_lots_obligatoires_et_peremption(self):
        with self.assertRaises(ValidationError):
            self.entree(self.reactif, 5, 25000)  # n° de lot manquant
        with self.assertRaises(ValidationError):
            self.entree(self.reactif, 5, 25000, lot="L1")  # date de péremption manquante

    def test_sortie_par_peremption_la_plus_proche(self):
        self.entree(self.reactif, 5, 25000, lot="L-TARD", per=AUJ + timedelta(days=300))
        self.entree(self.reactif, 5, 25000, lot="L-PROCHE", per=AUJ + timedelta(days=40))
        self.entree(self.reactif, 5, 25000, lot="L-PERIME", per=AUJ - timedelta(days=3))
        _, sorties = services.sortir(self.central, self.reactif, 7, AUJ, ("TEST", 1, "T"), self.mag1, direction=self.tech)
        assert [(s[0].numero_lot, s[1]) for s in sorties] == [("L-PROCHE", D("5")), ("L-TARD", D("2"))]
        self.assertEqual(LotStock.objects.get(numero_lot="L-PROCHE").statut, "EPUISE")
        # il reste 3 utilisables (lot périmé exclu) : 4 demandés échoue
        with self.assertRaises(ValidationError):
            services.sortir(self.central, self.reactif, 4, AUJ, ("TEST", 1, "T"), self.mag1, direction=self.tech)

    def test_quarantaine_et_rebut_des_perimes(self):
        self.entree(self.reactif, 5, 25000, lot="L1", per=AUJ + timedelta(days=100))
        self.entree(self.reactif, 3, 25000, lot="LP", per=AUJ - timedelta(days=1))
        lot = LotStock.objects.get(numero_lot="L1")
        with self.assertRaises(ValidationError):
            services.quarantaine(lot, self.mag1, True, "")
        services.quarantaine(lot, self.mag1, True, "Flacon endommagé")
        with self.assertRaises(ValidationError):
            services.sortir(self.central, self.reactif, 1, AUJ, ("TEST", 1, "T"), self.mag1, direction=self.tech)
        services.quarantaine(lot, self.mag1, False)
        bon = services.rebuter_perimes(self.central, self.mag1)
        self.assertEqual((bon.motif, bon.statut, bon.valeur_totale), ("REBUT", "VALIDE", D("75000.00")))
        self.assertEqual(self.niveau(self.reactif).quantite, D("5"))
        with self.assertRaises(ValidationError):
            services.rebuter_perimes(self.central, self.mag1)


class DocumentsTests(Base):
    def test_bon_entree_achat(self):
        with self.assertRaises(ValidationError):
            services.creer_bon_entree(self.agent, self.central, [{"article": self.papier, "quantite": 10}], fournisseur=self.fourn)  # pas gestionnaire
        with self.assertRaises(ValidationError):
            services.creer_bon_entree(self.mag1, self.central, [{"article": self.papier, "quantite": 10}])  # fournisseur requis pour un achat
        bon = services.creer_bon_entree(self.mag1, self.central, [{"article": self.papier, "quantite": 10, "cout_unitaire": 3100}], fournisseur=self.fourn, reference_bl="BL-9")
        self.assertTrue(bon.numero.startswith("BE-"))
        with self.assertRaises(ValidationError):
            services.valider_bon_entree(bon, self.mag1)  # séparation des tâches
        services.valider_bon_entree(bon, self.mag2)
        self.assertEqual(self.niveau().valeur, D("31000.00"))
        with self.assertRaises(ValidationError):
            services.valider_bon_entree(bon, self.mag2)
        don = services.creer_bon_entree(self.mag1, self.central, [{"article": self.papier, "quantite": 5, "cout_unitaire": 3000}], origine="DON")
        services.valider_bon_entree(don, self.mag1)  # pas de séparation pour un don

    def test_bon_sortie_et_consommations(self):
        self.entree(self.papier, 100, 3000)
        with self.assertRaises(ValidationError):
            services.creer_bon_sortie(self.mag1, self.central, [{"article": self.papier, "quantite": 10}])  # service bénéficiaire requis
        b1 = services.creer_bon_sortie(self.mag1, self.central, [{"article": self.papier, "quantite": 30}], direction=self.tech)
        services.valider_bon_sortie(b1, self.mag1)
        b2 = services.creer_bon_sortie(self.mag1, self.central, [{"article": self.papier, "quantite": 10}], direction=self.rh)
        services.valider_bon_sortie(b2, self.mag1)
        self.assertEqual(b1.valeur_totale, D("90000.00"))
        b3 = services.creer_bon_sortie(self.mag1, self.central, [{"article": self.papier, "quantite": 500}], direction=self.rh)
        with self.assertRaises(ValidationError):
            services.valider_bon_sortie(b3, self.mag1)  # stock insuffisant
        c = services.consommations()
        par = {r["direction"]: r["valeur"] for r in c["par_direction"]}
        self.assertEqual((par["Direction technique test"], par["Direction RH test"], c["total"]), (D("90000.00"), D("30000.00"), D("120000.00")))
        self.assertEqual(c["mensuel"][0]["valeur"], D("120000.00"))
        self.assertEqual(services.consommations(direction=self.rh)["total"], D("30000.00"))

    def test_transfert_conserve_lots_et_valeur(self):
        self.entree(self.reactif, 6, 20000, lot="LT", per=AUJ + timedelta(days=90))
        with self.assertRaises(ValidationError):
            services.creer_transfert(self.mag1, self.central, self.central, [{"article": self.reactif, "quantite": 1}])
        t = services.creer_transfert(self.mag1, self.central, self.labo, [{"article": self.reactif, "quantite": 4}])
        with self.assertRaises(ValidationError):
            services.recevoir_transfert(t, self.mag2)  # pas encore expédié
        services.expedier_transfert(t, self.mag1)
        self.assertEqual(self.niveau(self.reactif).quantite, D("2"))
        with self.assertRaises(ValidationError):
            services.recevoir_transfert(t, self.mag1)  # mag1 ne gère pas le magasin du laboratoire
        services.recevoir_transfert(t, self.mag2)
        n = self.niveau(self.reactif, self.labo)
        self.assertEqual((n.quantite, n.valeur), (D("4"), D("80000.00")))
        lot = LotStock.objects.get(magasin=self.labo, numero_lot="LT")
        self.assertEqual((lot.quantite, lot.date_peremption), (D("4"), AUJ + timedelta(days=90)))
        total = NiveauStock.objects.filter(article=self.reactif).aggregate(v=Sum("valeur"))["v"]
        self.assertEqual(total, D("120000.00"))  # la valeur totale est conservée


class DemandesEtInventairesTests(Base):
    def test_demande_interne_servie(self):
        self.entree(self.papier, 50, 3000)
        d = services.creer_demande(self.chef, self.central, [{"article": self.papier, "quantite": 30}], "Fournitures du service")
        with self.assertRaises(ValidationError):
            services.decider_demande(d, self.mag1, "VALIDEE")  # pas encore soumise
        services.soumettre_demande(d, self.chef)
        with self.assertRaises(ValidationError):
            services.decider_demande(d, self.agent, "VALIDEE")  # pas gestionnaire
        with self.assertRaises(ValidationError):
            services.decider_demande(d, self.mag1, "REJETEE", motif="")
        ligne = d.lignes.get()
        services.decider_demande(d, self.mag1, "VALIDEE", {str(ligne.pk): 20})
        ligne.refresh_from_db()
        self.assertEqual(ligne.quantite_accordee, D("20"))
        bon = services.servir_demande(d, self.mag1)
        d.refresh_from_db()
        self.assertEqual((d.statut, bon.statut, bon.valeur_totale, bon.direction), ("SERVIE", "VALIDE", D("60000.00"), self.tech))
        self.assertEqual(self.niveau().quantite, D("30"))
        with self.assertRaises(ValidationError):
            services.creer_demande(self.agent, self.central, [{"article": self.papier, "quantite": 1}], "Autre direction", direction=self.rh)

    def test_demande_de_reapprovisionnement_vers_depense(self):
        d = services.creer_demande(self.chef, self.central, [{"article": self.papier, "quantite": 100}], "Réassort papier", type_demande="ACHAT")
        services.soumettre_demande(d, self.chef)
        services.decider_demande(d, self.mag1, "VALIDEE")
        with self.assertRaises(ValidationError):
            services.servir_demande(d, self.mag1)  # une demande d'achat ne se sert pas
        dossier = services.transformer_en_depense(d, self.mag1)
        d.refresh_from_db()
        self.assertEqual((d.statut, dossier.montant_estime, dossier.type_depense, dossier.statut), ("TRANSFORMEE", D("300000.00"), "ACHAT", "BROUILLON"))
        self.assertEqual(d.dossier_depense, dossier)
        self.assertTrue(DossierDepense.objects.filter(pk=dossier.pk).exists())

    def test_inventaire_et_ajustement(self):
        self.entree(self.papier, 100, 3000)
        self.entree(self.reactif, 6, 20000, lot="LI", per=AUJ + timedelta(days=200))
        inv = services.ouvrir_inventaire(self.mag1, self.central, "Inventaire annuel")
        self.assertEqual(inv.lignes.count(), 2)
        with self.assertRaises(ValidationError):
            services.ouvrir_inventaire(self.mag1, self.central, "Doublon")
        lp = inv.lignes.get(article=self.papier)
        lr = inv.lignes.get(article=self.reactif)
        services.compter(lp, self.mag1, 95)  # manque 5
        with self.assertRaises(ValidationError):
            services.cloturer_inventaire_stock(inv, self.mag1)  # une ligne non comptée
        services.compter(lr, self.mag1, 7)  # excédent de 1
        r = services.resume_inventaire(inv)
        self.assertEqual((r["ecarts"], r["valeur_ecart"]), (2, D("5000.00")))  # -5 x 3000 + 1 x 20000
        services.cloturer_inventaire_stock(inv, self.mag1)
        with self.assertRaises(ValidationError):
            services.ajuster_inventaire(inv, self.mag1)  # même gestionnaire que celui qui a ouvert
        inv, n = services.ajuster_inventaire(inv, self.mag2)
        self.assertEqual((n, inv.statut), (2, "AJUSTE"))
        self.assertEqual(self.niveau().quantite, D("95"))
        self.assertEqual(self.niveau(self.reactif).quantite, D("7"))
        self.assertEqual(LotStock.objects.get(numero_lot="LI").quantite, D("7"))
        types = set(MouvementStock.objects.filter(document_type="INVENTAIRE").values_list("type_mouvement", flat=True))
        self.assertEqual(types, {"AJUSTEMENT_PLUS", "AJUSTEMENT_MOINS"})

    def test_alertes(self):
        self.assertTrue(any(a["titre"].startswith("Rupture : Ramette") for a in services.alertes()))
        self.entree(self.papier, 4, 3000)
        self.assertTrue(any("stock de sécurité" in a["titre"] for a in services.alertes()))
        self.entree(self.papier, 10, 3000)
        self.assertTrue(any("À réapprovisionner : Ramette" in a["titre"] and "100" in a["detail"] for a in services.alertes()))
        self.entree(self.papier, 100, 3000)
        self.assertFalse([a for a in services.alertes() if "Ramette" in a["titre"]])
        self.entree(self.reactif, 2, 20000, lot="LA", per=AUJ + timedelta(days=30))
        Parametre.objects.filter(cle="stock_alerte_peremption_jours").update(valeur="60")
        self.assertTrue(any(a["titre"].startswith("Péremption proche") for a in services.alertes()))
        self.entree(self.reactif, 1, 20000, lot="LB", per=AUJ - timedelta(days=2))
        self.assertTrue(any(a["titre"].startswith("Lot périmé") and a["niveau"] == "critique" for a in services.alertes()))


class ReprisesTests(Base):
    def test_import_du_stock_existant(self):
        from daaf_stock.models import ArticleStock as ArticleAdmin
        from stock.models import Article as ArticleLabo, CategorieArticle, Lot

        cat = CategorieArticle.objects.create(nom="Réactifs analytiques", code="RA")
        a = ArticleLabo.objects.create(reference_interne="LAB-1", designation="Étalon pH 7", categorie=cat, unite_mesure="Flacon", quantite_stock=12, seuil_alerte=3, prix_unitaire=5000)
        Lot.objects.create(article=a, numero_lot="E1", quantite_initiale=8, quantite_restante=8, date_peremption=AUJ + timedelta(days=120))
        ArticleAdmin.objects.create(reference="ADM-1", designation="Agrafes", unite="Boîte", quantite_stock=40, seuil_alerte=10, prix_unitaire=800)
        r = services.importer_stock_existant(self.resp)
        self.assertEqual((r["labo"], r["admin"], r["bons"]), (1, 1, 2))
        art = ArticleStock.objects.get(source_stock_labo=a)
        self.assertEqual(art.seuil_reappro, D("3"))
        n = NiveauStock.objects.get(article=art)
        self.assertEqual((n.quantite, n.valeur), (D("12"), D("60000.00")))
        self.assertEqual(sorted(LotStock.objects.filter(article=art).values_list("numero_lot", flat=True)), ["E1", "REPRISE"])
        self.assertEqual(NiveauStock.objects.get(article__source_stock_admin__isnull=False).quantite, D("40"))
        self.assertEqual(services.importer_stock_existant(self.resp), {"labo": 0, "admin": 0, "bons": 0})  # idempotent
        a.refresh_from_db()
        self.assertEqual(a.quantite_stock, 12)  # l'ancienne table n'est pas modifiée


class ApiTests(Base):
    def test_acces_et_catalogue(self):
        a = self.as_(self.chef).get(API + "acces/").data
        self.assertEqual((a["gestionnaire"], a["responsable"], a["membre_finance"]), (False, True, False))
        self.assertTrue(self.as_(self.mag1).get(API + "acces/").data["gestionnaire"])
        self.assertEqual(len(rows(self.as_(self.chef).get(API + "articles/"))), 2)  # le catalogue est lisible pour demander
        self.assertEqual(self.as_(self.chef).post(API + "articles/", {"designation": "X", "categorie": self.papier.categorie_id}, format="json").status_code, 403)
        self.assertEqual(self.as_(self.chef).get(API + "dashboard/").status_code, 403)
        self.assertEqual(self.as_(self.chef).get(API + "mouvements/").status_code, 403)
        self.assertEqual(self.as_(self.mag1).post(API + "articles/", {"designation": "Stylos bleus", "categorie": self.papier.categorie_id, "unite": "Boîte"}, format="json").status_code, 201)

    def test_parcours_entree_demande_sortie(self):
        c = self.as_(self.mag1)
        r = c.post(API + "entrees/creer/", {"magasin": self.central.pk, "fournisseur": self.fourn.pk, "lignes": [{"article": self.papier.pk, "quantite": 50, "cout_unitaire": 3000}]}, format="json")
        self.assertEqual(r.status_code, 201, r.content)
        bid = r.data["id"]
        self.assertEqual(D(str(r.data["montant"])), D("150000"))
        self.assertEqual(c.post(API + f"entrees/{bid}/valider/").status_code, 400)  # même gestionnaire
        self.assertEqual(self.as_(self.mag2).post(API + f"entrees/{bid}/valider/").status_code, 200)
        art = [x for x in rows(self.as_(self.mag1).get(API + "articles/")) if x["id"] == self.papier.pk][0]
        self.assertEqual((D(str(art["quantite"])), art["statut_stock"]), (D("50"), "NORMAL"))
        # demande par un responsable de direction
        c = self.as_(self.chef)
        r = c.post(API + "demandes/creer/", {"magasin": self.central.pk, "objet": "Papier du service", "lignes": [{"article": self.papier.pk, "quantite": 10}], "soumettre": True}, format="json")
        self.assertEqual(r.status_code, 201, r.content)
        did = r.data["id"]
        self.assertEqual(r.data["statut"], "SOUMISE")
        self.assertEqual(r.data["actions"], [])
        self.assertEqual(len(rows(c.get(API + "demandes/"))), 1)
        c = self.as_(self.mag1)
        self.assertEqual(rows(c.get(API + "demandes/?a_traiter=1"))[0]["actions"], ["valider", "rejeter"])
        self.assertEqual(c.post(API + f"demandes/{did}/agir/", {"action": "valider"}, format="json").data["statut"], "VALIDEE")
        r = c.post(API + f"demandes/{did}/agir/", {"action": "servir"}, format="json")
        self.assertEqual((r.status_code, r.data["statut"]), (200, "SERVIE"))
        self.assertEqual(self.niveau().quantite, D("40"))
        self.assertEqual(len(rows(c.get(API + "sorties/"))), 1)
        self.assertEqual(len(rows(c.get(API + "mouvements/?type=SORTIE"))), 1)
        # le responsable ne voit que la consommation de sa direction
        conso = self.as_(self.chef).get(API + "etats/consommations/").data
        self.assertEqual(D(str(conso["total"])), D("30000"))
        self.assertEqual(self.as_(self.agent).get(API + "etats/consommations/").status_code, 403)
        c = self.as_(self.mag1)
        # états
        self.assertEqual(D(str(c.get(API + "etats/stock/").data["total"])), D("120000"))
        self.assertTrue(c.get(API + "etats/stock/?fmt=xlsx").content.startswith(b"PK"))
        self.assertTrue(self.as_(self.resp).get(API + "etats/consommations/?fmt=xlsx").content.startswith(b"PK"))
        self.assertEqual(self.as_(self.resp).get(API + "etats/valorisation/").data["lignes"][0]["compte"], "31")
        self.assertEqual(D(str(c.get(API + "dashboard/").data["valeur"])), D("120000"))
        self.assertEqual(self.as_(self.resp).post(API + "importer-existant/").status_code, 200)
        self.assertEqual(self.as_(self.mag1).post(API + "importer-existant/").status_code, 403)

    def test_inventaire_api(self):
        self.entree(self.papier, 10, 3000)
        c = self.as_(self.mag1)
        r = c.post(API + "inventaires/ouvrir/", {"magasin": self.central.pk, "libelle": "Contrôle trimestriel"}, format="json")
        self.assertEqual(r.status_code, 201, r.content)
        iid = r.data["id"]
        ligne = c.get(API + f"inventaires/{iid}/lignes/").data[0]
        self.assertEqual(c.post(API + f"inventaires/{iid}/compter/", {"ligne": ligne["id"], "quantite": 9}, format="json").status_code, 200)
        self.assertEqual(c.post(API + f"inventaires/{iid}/cloturer/", {}, format="json").data["statut"], "CLOS")
        self.assertEqual(len(c.get(API + f"inventaires/{iid}/lignes/?ecarts=1").data), 1)
        self.assertEqual(self.as_(self.mag2).post(API + f"inventaires/{iid}/ajuster/", {}, format="json").data["ajustements"], 1)
        self.assertEqual(self.niveau().quantite, D("9"))
