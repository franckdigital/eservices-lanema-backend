from datetime import date, timedelta
from decimal import Decimal

from django.core.management import call_command
from django.db.models import Sum
from django.test import TestCase
from django.utils import timezone
from rest_framework.exceptions import ValidationError
from rest_framework.test import APIClient

from budget.models import LigneBudgetaire
from core.models import Direction
from expenses.models import DossierDepense
from referentiels.models import ExerciceBudgetaire, Tiers
from treasury.permissions import est_comptable  # noqa: F401
from workflow import engine
from workflow.tests import creer

from . import services
from .models import CategorieImmobilisation, Immobilisation, Localisation

API = "/api/finance/patrimoine/"
AUJ = timezone.localdate()


def rows(r):
    return r.data["results"] if isinstance(r.data, dict) and "results" in r.data else r.data


class Base(TestCase):
    @classmethod
    def setUpTestData(cls):
        call_command("setup_daaf_lot1", "--sans-tiers", verbosity=0)
        cls.daaf_dir = Direction.objects.get(nom="Direction Administrative et Financière - DAAF")
        cls.sf = Direction.objects.get(nom="DAAF — Service financier")
        cls.ac = Direction.objects.get(nom="Agence comptable")
        cls.tech = Direction.objects.create(nom="Direction technique test")
        cls.daaf = creer("daaf", "DIRECTEUR", cls.daaf_dir)
        cls.resp = creer("resp", "CHEF_SERVICE", cls.sf)
        cls.acdir = creer("acdir", "DIRECTEUR", cls.ac)
        cls.chef = creer("chef", "DIRECTEUR", cls.tech)
        cls.agent = creer("agent", "AGENT", cls.tech)
        cls.ex = ExerciceBudgetaire.objects.get(est_courant=True)
        cls.labo = CategorieImmobilisation.objects.get(code="LABO")
        cls.terrain = CategorieImmobilisation.objects.get(code="TERRAIN")
        cls.salle = Localisation.objects.create(code="S1", libelle="Salle 1")
        cls.salle2 = Localisation.objects.create(code="S2", libelle="Salle 2")
        cls.fourn = Tiers.objects.create(raison_sociale="Fournisseur patrimoine", type_tiers="FOURNISSEUR")

    def setUp(self):
        self.c = APIClient()

    def as_(self, u):
        self.c.force_authenticate(u)
        return self.c

    def bien(self, valeur=1200000, duree=4, debut=None, cat=None, **kw):
        debut = debut or date(self.ex.date_debut.year, 1, 1)
        return services.creer_immobilisation(self.resp, designation="Balance de précision", categorie=cat or self.labo, date_acquisition=debut, valeur_acquisition=valeur,
                                             duree_ans=duree, direction=self.tech, localisation=self.salle, **kw)


class ImmobilisationTests(Base):
    def test_creation_et_numero(self):
        b = self.bien()
        self.assertTrue(b.numero.startswith("LAB-") and b.numero.endswith(f"{b.pk:05d}"))
        self.assertEqual(b.mouvements.get().type_mouvement, "ACQUISITION")
        with self.assertRaises(ValidationError):
            self.bien(valeur=0)
        with self.assertRaises(ValidationError):
            services.creer_immobilisation(self.resp, designation="Sans durée", categorie=CategorieImmobilisation.objects.create(code="X", libelle="X", prefixe="X", amortissable=True),
                                          date_acquisition=AUJ, valeur_acquisition=1000)
        from referentiels.models import Parametre

        Parametre.objects.filter(cle="patrimoine_seuil_capitalisation").update(valeur="500000")
        with self.assertRaises(ValidationError):
            self.bien(valeur=100000)

    def test_amortissement_lineaire_prorata_jours(self):
        b = self.bien(valeur=1200000, duree=4, valeur_residuelle=Decimal("0"))
        an = self.ex.date_debut.year
        plan = services.plan_amortissement(b)
        self.assertEqual(len(plan), 4)
        self.assertEqual(sum(p["dotation"] for p in plan), Decimal("1200000"))  # le plan solde exactement la base
        self.assertEqual(plan[-1]["vnc"], Decimal("0"))
        self.assertTrue(all(plan[i]["cumul"] < plan[i + 1]["cumul"] for i in range(3)))
        self.assertEqual(services.amortissement_cumule(b, date(an - 1, 12, 31)), Decimal("0"))
        # avec valeur résiduelle : la base est réduite
        r = self.bien(valeur=1000000, duree=2, valeur_residuelle=Decimal("200000"))
        self.assertEqual(services.amortissement_cumule(r, date(an + 5, 1, 1)), Decimal("800000"))
        # un terrain ne s'amortit pas
        t = self.bien(valeur=5000000, cat=self.terrain)
        self.assertEqual((t.duree_ans, services.amortissement_cumule(t, date(an + 10, 1, 1)), services.plan_amortissement(t)), (None, Decimal("0"), []))

    def test_mise_en_service_tardive(self):
        an = self.ex.date_debut.year
        b = self.bien(valeur=365000, duree=1, date_mise_en_service=date(an, 7, 1))
        # 1er juillet : 184 jours restants dans l'année sur 365 de plan
        self.assertEqual(services.amortissement_cumule(b, date(an, 12, 31)), Decimal("184000"))
        self.assertEqual(services.amortissement_cumule(b, date(an, 6, 30)), Decimal("0"))

    def test_dotations_idempotentes_et_comptabilisation(self):
        b = self.bien(valeur=1200000, duree=4)
        n = services.calculer_dotations(self.ex, self.acdir)
        self.assertEqual(n, 1)
        self.assertEqual(services.calculer_dotations(self.ex, self.acdir), 1)  # idempotent
        self.assertEqual(b.amortissements.count(), 1)
        ligne = b.amortissements.get()
        self.assertEqual(ligne.vnc, Decimal("1200000") - ligne.cumul)
        e, k = services.comptabiliser_dotations(self.ex, self.acdir)
        self.assertEqual(k, 1)
        sums = e.lignes.aggregate(d=Sum("debit"), c=Sum("credit"))
        self.assertEqual(sums["d"], sums["c"])
        self.assertEqual(sums["d"], ligne.dotation)
        with self.assertRaises(ValidationError):
            services.comptabiliser_dotations(self.ex, self.acdir)  # déjà comptabilisées
        ligne.refresh_from_db()
        self.assertEqual(ligne.statut, "COMPTABILISE")

    def test_depreciation(self):
        b = self.bien()
        with self.assertRaises(ValidationError):
            services.constater_depreciation(b, self.resp, 5000000, "Trop")
        with self.assertRaises(ValidationError):
            services.constater_depreciation(b, self.resp, 100, "")
        services.constater_depreciation(b, self.resp, 100000, "Panne irréparable du capteur")
        self.assertEqual(services.depreciation_cumulee(b), Decimal("100000"))
        with self.assertRaises(ValidationError):
            services.constater_depreciation(b, self.resp, -200000, "Reprise excessive")
        services.constater_depreciation(b, self.resp, -40000, "Réparation")
        self.assertEqual(services.depreciation_cumulee(b), Decimal("60000"))
        self.assertEqual(services.vnc(b, AUJ), b.valeur_acquisition - services.amortissement_cumule(b, AUJ) - Decimal("60000"))

    def test_affectation_transfert_restitution(self):
        b = self.bien()
        b.localisation = None
        b.direction = None
        b.save()
        with self.assertRaises(ValidationError):
            services.affecter(b, self.resp)
        m = services.affecter(b, self.resp, direction=self.tech, localisation=self.salle, responsable=self.agent)
        self.assertEqual(m.type_mouvement, "AFFECTATION")
        m2 = services.affecter(b, self.resp, localisation=self.salle2, motif="Réorganisation")
        self.assertEqual((m2.type_mouvement, "Salle 1" in m2.depuis), ("TRANSFERT", True))
        services.restituer(b, self.resp)
        b.refresh_from_db()
        self.assertEqual((b.localisation, b.responsable), (self.salle2, None))

    def test_maintenance(self):
        b = self.bien()
        m = services.planifier_maintenance(b, self.resp, date_prevue=AUJ + timedelta(days=5), description="Étalonnage annuel", type_maintenance="PREVENTIVE", periodicite_jours=365)
        services.demarrer_maintenance(m, self.resp)
        b.refresh_from_db()
        self.assertEqual(b.statut, "EN_MAINTENANCE")
        services.terminer_maintenance(m, self.resp, 85000)
        b.refresh_from_db()
        self.assertEqual(b.statut, "EN_SERVICE")
        suivante = b.maintenances.filter(statut="PLANIFIEE").get()
        self.assertEqual(suivante.date_prevue, m.date_fin + timedelta(days=365))
        with self.assertRaises(ValidationError):
            services.terminer_maintenance(m, self.resp, 1)


class SortieEtInventaireTests(Base):
    def test_sortie_validee_et_comptabilisee(self):
        b = self.bien(valeur=1200000, duree=4)
        with self.assertRaises(ValidationError):
            services.demander_sortie(b, self.daaf, "REFORME", AUJ, "x")  # la DAAF ne demande pas
        with self.assertRaises(ValidationError):
            services.demander_sortie(b, self.resp, "REFORME", AUJ, "")  # motif requis
        s = services.demander_sortie(b, self.resp, "CESSION", AUJ, "Remplacé par un modèle récent", 300000, "Société X")
        with self.assertRaises(ValidationError):
            services.demander_sortie(b, self.resp, "REFORME", AUJ, "doublon")
        b.refresh_from_db()
        self.assertEqual(b.statut, "EN_SERVICE")  # pas encore validée
        engine.decider(s.instance_validation, self.daaf, "APPROUVE")
        s.refresh_from_db()
        b.refresh_from_db()
        self.assertEqual((s.statut, b.statut, b.date_sortie), ("APPROUVEE", "CEDE", AUJ))
        self.assertEqual(s.vnc_sortie, b.valeur_acquisition - services.amortissement_cumule(b, AUJ))
        self.assertEqual(services.amortissement_cumule(b, AUJ + timedelta(days=900)), services.amortissement_cumule(b, AUJ))  # l'amortissement s'arrête
        e = services.comptabiliser_sortie(s, self.acdir)
        sums = e.lignes.aggregate(d=Sum("debit"), c=Sum("credit"))
        self.assertEqual(sums["d"], sums["c"])
        s.refresh_from_db()
        self.assertEqual(s.statut, "COMPTABILISEE")
        with self.assertRaises(ValidationError):
            services.demander_sortie(b, self.resp, "REFORME", AUJ, "déjà sorti")
        r = self.bien()
        s2 = services.demander_sortie(r, self.resp, "REFORME", AUJ, "Hors d'usage")
        engine.decider(s2.instance_validation, self.daaf, "REJETE", "Faire expertiser")
        s2.refresh_from_db()
        r.refresh_from_db()
        self.assertEqual((s2.statut, r.statut), ("REJETEE", "EN_SERVICE"))

    def test_inventaire_physique(self):
        b1, b2, b3 = self.bien(), self.bien(), self.bien()
        b3.localisation = self.salle2
        b3.save()
        inv = services.ouvrir_inventaire(self.resp, "Inventaire Salle 1", self.ex, localisation=self.salle)
        self.assertEqual(inv.lignes.count(), 2)  # b3 est dans une autre salle
        with self.assertRaises(ValidationError):
            services.pointer(inv, self.resp, immobilisation=b3)  # hors périmètre
        l1 = services.pointer(inv, self.resp, code=f"LANEMA|{b1.numero}")  # contenu du QR code
        self.assertEqual(l1.constat, "PRESENT")
        l2 = services.pointer(inv, self.resp, code=b2.qr_jeton, localisation=self.salle2)
        self.assertEqual(l2.constat, "DEPLACE")
        self.assertEqual(services.resume_inventaire(inv)["avancement"], 100.0)
        services.cloturer_inventaire(inv, self.resp)
        with self.assertRaises(ValidationError):
            services.pointer(inv, self.resp, immobilisation=b1)  # clos
        services.regulariser_ligne(l2, self.resp)
        b2.refresh_from_db()
        self.assertEqual(b2.localisation, self.salle2)
        with self.assertRaises(ValidationError):
            services.regulariser_ligne(l2, self.resp)
        inv2 = services.ouvrir_inventaire(self.resp, "Inventaire 2", self.ex, direction=self.tech)
        services.pointer(inv2, self.resp, immobilisation=b1)
        with self.assertRaises(ValidationError):
            services.cloturer_inventaire(inv2, self.resp)  # biens à vérifier
        services.cloturer_inventaire(inv2, self.resp, forcer=True)
        self.assertEqual(inv2.lignes.filter(constat="ABSENT").count(), 2)

    def test_qr_et_etiquettes(self):
        b = self.bien()
        svg = services.qr_svg(b)
        self.assertIn("<svg", svg)
        self.assertTrue(services.etiquettes_pdf([b, self.bien()]).startswith(b"%PDF"))
        self.assertEqual(services.contenu_qr(b), f"LANEMA|{b.numero}")

    def test_etats(self):
        b = self.bien(valeur=1200000, duree=4)
        self.bien(valeur=5000000, cat=self.terrain)
        etat = services.etat_par_categorie(self.ex)
        par = {r["code"]: r for r in etat}
        self.assertEqual(par["TERRAIN"]["vnc"], Decimal("5000000"))
        self.assertEqual(par["LABO"]["brut"], Decimal("1200000"))
        self.assertEqual(par["LABO"]["vnc"], Decimal("1200000") - par["LABO"]["amortissements"])
        reg = services.registre(AUJ)
        self.assertEqual(len(reg), 2)
        d = services.dashboard(self.ex)
        self.assertEqual(d["nombre"], 2)
        self.assertEqual(d["brut"], Decimal("6200000"))
        self.assertEqual(services.fiche_vie(b)["vnc"], services.vnc(b))


class ApiTests(Base):
    def test_droits_et_parcours(self):
        b = self.bien()
        self.assertEqual(self.as_(self.agent).get(API + "dashboard/").status_code, 403)
        c = self.as_(self.chef)  # responsable de direction : lecture de son périmètre
        r = c.get(API + "immobilisations/")
        self.assertEqual(r.status_code, 200)
        self.assertEqual(len(rows(r)), 1)
        self.assertEqual(c.post(API + "immobilisations/", {}, format="json").status_code, 403)
        c = self.as_(self.resp)
        r = c.post(API + "immobilisations/", {"designation": "Centrifugeuse", "categorie": self.labo.pk, "date_acquisition": str(AUJ), "valeur_acquisition": 2400000, "duree_ans": 8,
                                              "direction": self.tech.pk, "localisation": self.salle.pk}, format="json")
        self.assertEqual(r.status_code, 201, r.content)
        iid = r.data["id"]
        self.assertIn("affecter", r.data["actions"])
        r = c.post(API + f"immobilisations/{iid}/agir/", {"action": "affecter", "localisation": self.salle2.pk, "responsable": self.agent.pk}, format="json")
        self.assertEqual(r.status_code, 200, r.content)
        self.assertEqual(len(r.data["mouvements"]), 2)
        self.assertEqual(c.get(API + f"immobilisations/{iid}/").data["plan"][0]["annee"], AUJ.year if self.ex.date_debut.year == AUJ.year else self.ex.date_debut.year)
        qr = c.get(API + f"immobilisations/{iid}/qr/")
        self.assertIn(b"<svg", qr.content)
        scan = c.get(API + "immobilisations/scan/", {"code": f"LANEMA|{r.data['numero']}"})
        self.assertEqual(scan.status_code, 200)
        self.assertEqual(c.get(API + "immobilisations/scan/", {"code": "inconnu"}).status_code, 404)
        pdf = c.get(API + "immobilisations/etiquettes/")
        self.assertTrue(pdf.content.startswith(b"%PDF"))
        self.assertTrue(c.get(API + "etats/registre/?fmt=xlsx").content.startswith(b"PK"))
        self.assertTrue(c.get(API + f"etats/categories/?exercice={self.ex.pk}&fmt=xlsx").content.startswith(b"PK"))
        self.assertEqual(c.post(API + "amortissements/", {"action": "calculer"}, format="json").data["calculees"], 2)
        self.assertEqual(c.post(API + "amortissements/", {"action": "comptabiliser"}, format="json").status_code, 403)  # Agent comptable seul
        self.assertEqual(self.as_(self.acdir).post(API + "amortissements/", {"action": "comptabiliser"}, format="json").status_code, 200)
        g = self.as_(self.resp).get(API + "amortissements/")
        self.assertEqual({l["statut"] for l in g.data["lignes"]}, {"COMPTABILISE"})
        # une fois comptabilisé, la valeur n'est plus modifiable
        r = c.patch(API + f"immobilisations/{iid}/", {"valeur_acquisition": 1}, format="json")
        self.assertEqual(r.status_code, 400)
        r = c.patch(API + f"immobilisations/{iid}/", {"marque": "Eppendorf"}, format="json")
        self.assertEqual(r.status_code, 200)
        self.assertEqual(c.get(API + "dashboard/").data["nombre"], 2)
        self.assertEqual(c.get(API + "alertes/").status_code, 200)
        self.assertEqual(b.pk in [x["id"] for x in rows(c.get(API + "immobilisations/?search=Balance"))], True)

    def test_immobiliser_une_depense(self):
        ligne = LigneBudgetaire.objects.create(exercice=self.ex, libelle="Investissement labo", direction=self.tech, nature="INVESTISSEMENT")
        d = DossierDepense.objects.create(exercice=self.ex, direction=self.tech, demandeur=self.chef, type_depense="ACHAT", objet="Spectromètre", montant_estime=3000000,
                                          montant_liquide=3000000, statut="PAYE", fournisseur=self.fourn, ligne=ligne, facture_date=AUJ)
        c = self.as_(self.resp)
        a = c.get(API + "immobilisations/depenses-a-immobiliser/").data
        self.assertEqual([x["id"] for x in a], [d.pk])
        r = c.post(API + "immobilisations/depuis-depense/", {"dossier": d.pk, "categorie": self.labo.pk, "duree_ans": 8, "valeur_acquisition": 2000000}, format="json")
        self.assertEqual(r.status_code, 201, r.content)
        self.assertEqual((r.data["depense_numero"], r.data["fournisseur_nom"]), (d.numero, "Fournisseur patrimoine"))
        r = c.post(API + "immobilisations/depuis-depense/", {"dossier": d.pk, "categorie": self.labo.pk, "duree_ans": 8, "valeur_acquisition": 2000000}, format="json")
        self.assertEqual(r.status_code, 400)  # dépasse le montant du dossier
        r = c.post(API + "immobilisations/depuis-depense/", {"dossier": d.pk, "categorie": self.labo.pk, "duree_ans": 8, "valeur_acquisition": 1000000}, format="json")
        self.assertEqual(r.status_code, 201)
        self.assertEqual(c.get(API + "immobilisations/depenses-a-immobiliser/").data, [])
        brouillon = DossierDepense.objects.create(exercice=self.ex, direction=self.tech, demandeur=self.chef, type_depense="ACHAT", objet="Non liquidé", montant_estime=10, ligne=ligne)
        r = c.post(API + "immobilisations/depuis-depense/", {"dossier": brouillon.pk, "categorie": self.labo.pk, "duree_ans": 3}, format="json")
        self.assertEqual(r.status_code, 400)

    def test_inventaire_api(self):
        b = self.bien()
        c = self.as_(self.resp)
        r = c.post(API + "inventaires/", {"libelle": "Inventaire annuel", "date_inventaire": str(AUJ), "direction": self.tech.pk}, format="json")
        self.assertEqual(r.status_code, 201, r.content)
        iid = r.data["id"]
        self.assertEqual(r.data["resume"]["total"], 1)
        r = c.post(API + f"inventaires/{iid}/pointer/", {"code": b.numero, "constat": "PRESENT"}, format="json")
        self.assertEqual(r.status_code, 200, r.content)
        self.assertEqual(len(c.get(API + f"inventaires/{iid}/lignes/").data), 1)
        self.assertEqual(c.post(API + f"inventaires/{iid}/cloturer/", {}, format="json").data["statut"], "CLOS")
        self.assertEqual(self.as_(self.agent).post(API + "inventaires/", {"libelle": "x"}, format="json").status_code, 403)
