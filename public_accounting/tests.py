import shutil
import tempfile
from datetime import date, timedelta
from decimal import Decimal

from django.core.files.uploadedfile import SimpleUploadedFile
from django.core.management import call_command
from django.test import TestCase, override_settings
from rest_framework.exceptions import ValidationError
from rest_framework.test import APIClient

from budget.models import LigneBudgetaire, MouvementExecution
from comptabilite_ecritures.models import CompteComptable, JournalComptable
from core.models import Direction
from expenses.models import DossierDepense, PieceDossier
from referentiels.models import ExerciceBudgetaire, Tiers
from revenue.models import Encaissement, TitreRecette
from workflow.tests import creer

from . import services
from .models import Ecriture, PeriodeComptable

API = "/api/finance/comptabilite/"
AUJ = date.today()
MEDIA = tempfile.mkdtemp()


class ComptaBase(TestCase):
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
        cls.agent = creer("agent", "AGENT", cls.tech)
        cls.ex = ExerciceBudgetaire.objects.get(est_courant=True)
        cls.debiteur = Tiers.objects.create(raison_sociale="Client Compta", type_tiers="CLIENT")
        cls.fourn = Tiers.objects.create(raison_sociale="Fournisseur Compta", type_tiers="FOURNISSEUR")

    def setUp(self):
        self.c = APIClient()

    def as_(self, u):
        self.c.force_authenticate(u)
        return self.c

    def compte(self, numero):
        return CompteComptable.objects.get(numero=numero)

    def ecr(self, lignes, jour=None, code="OD", valider=True, libelle="Écriture de test"):
        e = services.creer_ecriture(self.acdir, journal=JournalComptable.objects.get(code=code), date_ecriture=jour or AUJ, libelle=libelle, lignes=lignes)
        return services.valider_ecriture(self.acdir, e) if valider else e

    def vente(self, montant=100000, jour=None):
        return self.ecr([{"compte": self.compte("521"), "debit": montant}, {"compte": self.compte("706"), "credit": montant}], jour, "VE", libelle="Vente")

    def charge(self, montant=30000, jour=None):
        return self.ecr([{"compte": self.compte("605"), "debit": montant}, {"compte": self.compte("521"), "credit": montant}], jour, "BQ", libelle="Achat")


class EcrituresTests(ComptaBase):
    def test_regles_de_saisie(self):
        j = JournalComptable.objects.get(code="OD")
        base = {"journal": j, "date_ecriture": AUJ, "libelle": "x"}
        with self.assertRaises(ValidationError):  # déséquilibrée
            services.creer_ecriture(self.acdir, **base, lignes=[{"compte": self.compte("521"), "debit": 100}, {"compte": self.compte("706"), "credit": 90}])
        with self.assertRaises(ValidationError):  # débit et crédit sur la même ligne
            services.creer_ecriture(self.acdir, **base, lignes=[{"compte": self.compte("521"), "debit": 100, "credit": 100}, {"compte": self.compte("706"), "credit": 100}])
        with self.assertRaises(ValidationError):  # une seule ligne
            services.creer_ecriture(self.acdir, **base, lignes=[{"compte": self.compte("521"), "debit": 100}])
        with self.assertRaises(ValidationError):  # compte de tiers sans tiers
            services.creer_ecriture(self.acdir, **base, lignes=[{"compte": self.compte("411"), "debit": 100}, {"compte": self.compte("706"), "credit": 100}])
        e = services.creer_ecriture(self.acdir, **base, lignes=[{"compte": self.compte("411"), "tiers": self.debiteur, "debit": 100}, {"compte": self.compte("706"), "credit": 100}])
        self.assertEqual((e.statut, e.numero), ("BROUILLON", ""))

    def test_validation_numerotation_et_immutabilite(self):
        e1, e2 = self.vente(), self.vente(5000)
        self.assertEqual(e1.numero, f"VE-{self.ex.code}-00001")
        self.assertEqual(e2.numero, f"VE-{self.ex.code}-00002")  # numérotation continue par journal
        with self.assertRaises(ValidationError):
            services.modifier_ecriture(self.acdir, e1, libelle="autre")
        with self.assertRaises(ValidationError):
            services.supprimer_ecriture(e1)
        brouillon = self.ecr([{"compte": self.compte("521"), "debit": 1}, {"compte": self.compte("706"), "credit": 1}], valider=False)
        services.modifier_ecriture(self.acdir, brouillon, libelle="corrigée")
        services.supprimer_ecriture(brouillon)

    def test_extourne(self):
        e = self.vente(40000)
        x = services.extourner(self.acdir, e)
        self.assertEqual((x.statut, x.origine, x.extourne_de_id), ("VALIDEE", "EXTOURNE", e.pk))
        l = x.lignes.get(compte__numero="521")
        self.assertEqual((l.debit, l.credit), (0, Decimal("40000")))  # sens inversé
        with self.assertRaises(ValidationError):
            services.extourner(self.acdir, e)  # déjà extournée
        with self.assertRaises(ValidationError):
            services.extourner(self.acdir, x)

    def test_periode_cloturee_bloque_la_saisie(self):
        e = self.vente()
        p = e.periode
        # on clôture toutes les périodes jusqu'à celle de l'écriture
        for per in PeriodeComptable.objects.filter(exercice=self.ex, date_debut__lte=p.date_debut).order_by("date_debut"):
            services.cloturer_periode(self.acdir, per)
        with self.assertRaises(ValidationError):
            self.vente()
        p.refresh_from_db()
        brouillon_possible = services.rouvrir_periode(self.acdir, p)
        self.assertEqual(brouillon_possible.statut, "OUVERTE")

    def test_cloture_de_periode_exige_zero_brouillon_et_ordre(self):
        self.ecr([{"compte": self.compte("521"), "debit": 1}, {"compte": self.compte("706"), "credit": 1}], valider=False)
        courante = PeriodeComptable.objects.get(exercice=self.ex, date_debut__lte=AUJ, date_fin__gte=AUJ)
        premiere = PeriodeComptable.objects.filter(exercice=self.ex).order_by("date_debut").first()
        with self.assertRaises(ValidationError):
            services.cloturer_periode(self.acdir, courante)  # brouillon présent (ou périodes antérieures ouvertes)
        if courante.pk != premiere.pk:
            with self.assertRaises(ValidationError):
                services.cloturer_periode(self.acdir, PeriodeComptable.objects.filter(exercice=self.ex).order_by("date_debut")[1])  # ordre : la première d'abord
        if courante.pk != premiere.pk:
            services.cloturer_periode(self.acdir, premiere)  # la première période, sans brouillon, se clôture

    def test_droits(self):
        body = {"journal": JournalComptable.objects.get(code="OD").pk, "libelle": "x", "date_ecriture": str(AUJ),
                "lignes": [{"compte": self.compte("521").pk, "debit": 10}, {"compte": self.compte("706").pk, "credit": 10}]}
        self.assertEqual(self.as_(self.resp).post(API + "ecritures/", body, format="json").status_code, 403)  # le Service financier lit seulement
        self.assertEqual(self.as_(self.resp).get(API + "ecritures/").status_code, 200)
        self.assertEqual(self.as_(self.agent).get(API + "ecritures/").status_code, 403)
        r = self.as_(self.acdir).post(API + "ecritures/", body, format="json")
        self.assertEqual(r.status_code, 201, r.content)
        v = self.c.post(f"{API}ecritures/{r.data['id']}/valider/")
        self.assertEqual((v.status_code, v.data["statut"]), (200, "VALIDEE"))
        # l'Agent comptable administre le plan comptable (jusqu'ici réservé à la DAAF)
        nouveau = {"numero": "6311", "intitule": "Commissions bancaires", "type_compte": "CHARGE"}
        self.assertEqual(self.as_(self.acdir).post("/api/finance/referentiels/plan-comptable/", nouveau, format="json").status_code, 201)
        self.assertEqual(self.as_(self.resp).post("/api/finance/referentiels/plan-comptable/", {**nouveau, "numero": "6312"}, format="json").status_code, 403)


class EtatsTests(ComptaBase):
    def test_balance_grand_livre_et_report(self):
        self.vente(100000)
        self.charge(30000)
        self.vente(5000, AUJ - timedelta(days=60))  # période antérieure : sert de report
        b = services.balance(AUJ - timedelta(days=30), AUJ)
        self.assertTrue(b["equilibree"])
        l706 = next(l for l in b["lignes"] if l["compte"] == "706")
        self.assertEqual((l706["report_credit"], l706["mouvement_credit"], l706["solde_crediteur"]), (Decimal("5000"), Decimal("100000"), Decimal("105000")))
        g = services.grand_livre(self.compte("521"), AUJ - timedelta(days=30), AUJ)
        self.assertEqual(g["report"], Decimal("5000"))
        self.assertEqual([l["solde"] for l in g["lignes"]], [Decimal("105000"), Decimal("75000")])
        # un brouillon n'apparaît pas dans les états
        self.ecr([{"compte": self.compte("521"), "debit": 999}, {"compte": self.compte("706"), "credit": 999}], valider=False)
        self.assertEqual(services.balance(AUJ - timedelta(days=30), AUJ)["totaux"]["mouvement_debit"], Decimal("130000"))
        c = self.as_(self.resp)
        self.assertEqual(c.get(f"{API}balance/?exercice={self.ex.pk}").status_code, 200)
        self.assertTrue(c.get(f"{API}balance/?fmt=xlsx").content.startswith(b"PK"))
        self.assertTrue(c.get(f"{API}grand-livre/?compte={self.compte('521').pk}&fmt=xlsx").content.startswith(b"PK"))
        self.assertTrue(c.get(f"{API}journal/?fmt=xlsx").content.startswith(b"PK"))
        self.assertEqual(c.get(API + "grand-livre/").status_code, 400)

    def test_lettrage(self):
        fac = self.ecr([{"compte": self.compte("411"), "tiers": self.debiteur, "debit": 118000}, {"compte": self.compte("706"), "credit": 100000}, {"compte": self.compte("443"), "credit": 18000}], code="VE")
        reg = self.ecr([{"compte": self.compte("521"), "debit": 118000}, {"compte": self.compte("411"), "tiers": self.debiteur, "credit": 118000}], code="BQ")
        l1, l2 = fac.lignes.get(compte__numero="411"), reg.lignes.get(compte__numero="411")
        with self.assertRaises(ValidationError):
            services.lettrer(self.acdir, [l1.pk])  # au moins deux lignes
        code = services.lettrer(self.acdir, [l1.pk, l2.pk])
        self.assertEqual(code, "AA")
        l1.refresh_from_db()
        self.assertEqual(l1.lettrage, "AA")
        with self.assertRaises(ValidationError):
            services.lettrer(self.acdir, [l1.pk, l2.pk])  # déjà lettrées
        self.assertEqual(services.delettrer(l1.compte_id, "AA"), 2)
        self.assertEqual(services.lettrage_auto(self.acdir, self.compte("411")), 1)  # même montant, même tiers
        # montants différents : pas de lettrage possible
        a = self.ecr([{"compte": self.compte("411"), "tiers": self.debiteur, "debit": 500}, {"compte": self.compte("706"), "credit": 500}])
        b = self.ecr([{"compte": self.compte("521"), "debit": 400}, {"compte": self.compte("411"), "tiers": self.debiteur, "credit": 400}])
        with self.assertRaises(ValidationError):
            services.lettrer(self.acdir, [a.lignes.get(compte__numero="411").pk, b.lignes.get(compte__numero="411").pk])
        aux = services.balance_auxiliaire("CLIENT")
        self.assertEqual((aux["lignes"][0]["solde"], aux["lignes"][0]["lignes_non_lettrees"]), (Decimal("100"), 2))


class GenerationEtJustificationTests(ComptaBase):
    def donnees(self):
        titre = TitreRecette.objects.create(exercice=self.ex, tiers=self.debiteur, direction=self.tech, libelle="Formation", montant_ht=100000, montant_tva=18000, montant_ttc=118000,
                                            statut="ENCAISSE", pris_en_charge_le=AUJ, date_echeance=AUJ)
        Encaissement.objects.create(titre=titre, montant=118000, mode="VIREMENT", reference="VIR-1", date_encaissement=AUJ)
        d = DossierDepense.objects.create(exercice=self.ex, direction=self.tech, demandeur=self.agent, type_depense="ACHAT", objet="Réactifs", montant_estime=50000, montant_engage=50000,
                                          montant_liquide=50000, montant_paye=20000, statut="PRIS_EN_CHARGE", fournisseur=self.fourn, pris_en_charge_le=AUJ)
        ligne = LigneBudgetaire.objects.create(exercice=self.ex, libelle="L", direction=self.tech)
        MouvementExecution.objects.create(ligne=ligne, type_mouvement="PAIEMENT", montant=20000, date_mouvement=AUJ, reference=d.numero)
        MouvementExecution.objects.create(ligne=ligne, type_mouvement="PAIEMENT", montant=777, date_mouvement=AUJ, reference="SANS-DOSSIER")
        return titre, d

    def test_generation_idempotente_et_contenu(self):
        titre, d = self.donnees()
        r = services.generer_auto(self.acdir)
        self.assertEqual(r["creees"], 4)  # titre, encaissement, prise en charge de la dépense, paiement
        self.assertTrue(any("SANS-DOSSIER" in x for x in r["ignorees"]))  # paiement sans dossier : à comptabiliser à la main
        self.assertEqual(services.generer_auto(self.acdir)["creees"], 0)  # relançable sans doublon
        self.assertEqual(Ecriture.objects.filter(statut="BROUILLON").count(), 4)
        e = Ecriture.objects.get(source_type="TITRE", source_id=titre.pk)
        lignes = {l.compte.numero: (l.debit, l.credit) for l in e.lignes.all()}
        self.assertEqual(lignes, {"411": (Decimal("118000"), 0), "706": (0, Decimal("100000")), "443": (0, Decimal("18000"))})
        dep = Ecriture.objects.get(source_type="DEPENSE", source_id=d.pk)
        self.assertEqual({l.compte.numero for l in dep.lignes.all()}, {"605", "401"})
        self.assertEqual(dep.lignes.get(compte__numero="401").tiers, self.fourn)
        # validation en lot puis états
        ok, erreurs = services.valider_lot(self.acdir, list(Ecriture.objects.values_list("pk", flat=True)))
        self.assertEqual((ok, erreurs), (4, []))
        aux_cl = services.balance_auxiliaire("CLIENT")
        self.assertEqual(aux_cl["total"], 0)  # titre encaissé en totalité
        aux_fo = services.balance_auxiliaire("FOURNISSEUR")
        self.assertEqual(aux_fo["total"], Decimal("30000"))  # 50 000 dus - 20 000 payés
        just = {j["compte"]: j for j in services.justification()}
        self.assertTrue(just["411"]["justifie"])
        self.assertTrue(just["401/47"]["justifie"])  # 30 000 en comptabilité = 30 000 de dossiers pris en charge non payés

    def test_periode_cloturee_signalee_sans_bloquer(self):
        self.donnees()
        for per in PeriodeComptable.objects.filter(exercice=self.ex, date_fin__lt=AUJ).order_by("date_debut"):
            services.cloturer_periode(self.acdir, per)
        TitreRecette.objects.create(exercice=self.ex, tiers=self.debiteur, direction=self.tech, libelle="Ancien", montant_ht=1000, montant_ttc=1000, statut="PRIS_EN_CHARGE",
                                    pris_en_charge_le=self.ex.date_debut, date_echeance=AUJ)
        r = services.generer_auto(self.acdir)
        if self.ex.date_debut < AUJ.replace(day=1):
            self.assertTrue(any("clôturée" in x for x in r["ignorees"]))

    def test_api_generation(self):
        self.donnees()
        r = self.as_(self.acdir).post(API + "ecritures/generer/", {}, format="json")
        self.assertEqual((r.status_code, r.data["creees"]), (200, 4))
        self.assertEqual(self.as_(self.resp).post(API + "ecritures/generer/", {}, format="json").status_code, 403)


class ClotureExerciceTests(ComptaBase):
    def suivant(self):
        an = self.ex.date_fin.year + 1
        ex = ExerciceBudgetaire.objects.create(code=str(an), libelle=f"Exercice {an}", date_debut=date(an, 1, 1), date_fin=date(an, 12, 31), statut="OUVERT")
        services.ensure_periodes(ex)
        return ex

    def test_cloture_complete(self):
        self.vente(100000)
        self.charge(30000)
        with self.assertRaises(ValidationError):
            services.cloturer_exercice(self.acdir, self.ex)  # confirmation requise
        with self.assertRaises(ValidationError):
            services.cloturer_exercice(self.acdir, self.ex, confirmer=True)  # périodes ouvertes
        for per in PeriodeComptable.objects.filter(exercice=self.ex).order_by("date_debut")[:11]:
            services.cloturer_periode(self.acdir, per)
        with self.assertRaises(ValidationError):
            services.cloturer_exercice(self.acdir, self.ex, confirmer=True)  # pas d'exercice suivant
        suivant = self.suivant()
        res = services.cloturer_exercice(self.acdir, self.ex, confirmer=True)
        self.assertEqual((res["resultat"], res["produits"], res["charges"]), (Decimal("70000"), Decimal("100000"), Decimal("30000")))
        self.ex.refresh_from_db()
        self.assertEqual(self.ex.statut, "CLOS")
        # les comptes de gestion sont soldés, le résultat est au compte 13
        b = services.balance(self.ex.date_debut, self.ex.date_fin)
        self.assertTrue(b["equilibree"])
        self.assertFalse([l for l in b["lignes"] if l["compte"].startswith(("6", "7")) and (l["solde_debiteur"] or l["solde_crediteur"])])
        self.assertEqual(next(l for l in b["lignes"] if l["compte"] == "13")["solde_crediteur"], Decimal("70000"))
        # à-nouveaux dans l'exercice suivant
        an = Ecriture.objects.get(origine="A_NOUVEAU")
        self.assertEqual(an.periode.exercice, suivant)
        self.assertEqual({l.compte.numero: (l.debit, l.credit) for l in an.lignes.all()}, {"521": (Decimal("70000"), 0), "13": (0, Decimal("70000"))})
        # l'exercice clos n'accepte plus d'écriture et les états de gestion excluent les opérations de clôture
        with self.assertRaises(ValidationError):
            self.vente()
        cr = services.compte_de_resultat(self.ex)
        self.assertEqual(cr["resultat"], Decimal("70000"))
        bi = services.bilan(self.ex)
        self.assertTrue(bi["equilibre"])

    def test_compte_financier(self):
        self.vente(100000)
        self.charge(30000)
        c = self.as_(self.acdir)
        with self.assertRaises(ValidationError):
            services.arreter_compte_financier(self.acdir, self.ex)  # périodes ouvertes
        for per in PeriodeComptable.objects.filter(exercice=self.ex).order_by("date_debut"):
            services.cloturer_periode(self.acdir, per)
        etats = c.get(f"{API}compte-financier/etats/?exercice={self.ex.pk}").data
        self.assertEqual((etats["fige"], Decimal(str(etats["compte_de_resultat"]["resultat"]))), (False, Decimal("70000")))
        cf = c.get(f"{API}compte-financier/?exercice={self.ex.pk}").data
        self.assertEqual(len(cf["annexes"]), 10)
        with override_settings(MEDIA_ROOT=MEDIA):
            a = c.post(f"{API}annexes/{cf['annexes'][0]['id']}/maj/", {"fichier": SimpleUploadedFile("balance.pdf", b"%PDF-1.4")}, format="multipart")
            self.assertEqual((a.status_code, a.data["statut"]), (200, "COLLECTEE"))
        self.assertEqual(c.post(f"{API}compte-financier/", {"action": "transmettre", "destinataire": "Cour des comptes", "exercice": self.ex.pk}, format="json").status_code, 400)  # pas encore arrêté
        r = c.post(f"{API}compte-financier/", {"action": "arreter", "exercice": self.ex.pk}, format="json")
        self.assertEqual((r.status_code, r.data["statut"]), (200, "ARRETE"))
        self.assertEqual(c.post(f"{API}compte-financier/", {"action": "arreter", "exercice": self.ex.pk}, format="json").status_code, 400)
        self.assertEqual(c.post(f"{API}annexes/{cf['annexes'][1]['id']}/maj/", {"statut": "COLLECTEE"}, format="json").status_code, 400)  # figé
        fige = c.get(f"{API}compte-financier/etats/?exercice={self.ex.pk}").data
        self.assertTrue(fige["fige"])
        self.assertEqual(Decimal(str(fige["compte_de_resultat"]["resultat"])), Decimal("70000"))
        pdf = c.get(f"{API}compte-financier/etats/?exercice={self.ex.pk}&fmt=pdf")
        self.assertTrue(pdf.content.startswith(b"%PDF"))
        t = c.post(f"{API}compte-financier/", {"action": "transmettre", "destinataire": "Cour des comptes", "reference": "CF-2026", "exercice": self.ex.pk}, format="json")
        self.assertEqual((t.status_code, t.data["statut"], len(t.data["transmissions"])), (200, "TRANSMIS", 1))

    @classmethod
    def tearDownClass(cls):
        super().tearDownClass()
        shutil.rmtree(MEDIA, ignore_errors=True)


class RecouvrementEtDepensesTests(ComptaBase):
    def test_poursuites(self):
        t = TitreRecette.objects.create(exercice=self.ex, tiers=self.debiteur, direction=self.tech, libelle="Impayé", montant_ht=1000, montant_ttc=1000, statut="PRIS_EN_CHARGE",
                                        pris_en_charge_le=AUJ - timedelta(days=90), date_echeance=AUJ - timedelta(days=60))
        c = self.as_(self.acdir)
        self.assertEqual(len(c.get(API + "poursuites/candidats/").data), 1)
        self.assertEqual(c.post(API + "poursuites/", {"titre": t.pk, "etape": "ADMISSION_NON_VALEUR"}, format="json").status_code, 400)  # motif requis
        r = c.post(API + "poursuites/", {"titre": t.pk, "etape": "MISE_EN_DEMEURE", "observation": "Courrier du jour"}, format="json")
        self.assertEqual(r.status_code, 201, r.content)
        self.assertEqual(self.as_(self.resp).post(API + "poursuites/", {"titre": t.pk, "etape": "CONTENTIEUX"}, format="json").status_code, 403)
        t.statut = "ENCAISSE"
        t.montant_encaisse = 1000
        t.save()
        c = self.as_(self.acdir)
        self.assertEqual(c.post(API + "poursuites/", {"titre": t.pk, "etape": "CONTENTIEUX"}, format="json").status_code, 400)  # soldé

    def test_controle_des_pieces(self):
        d = DossierDepense.objects.create(exercice=self.ex, direction=self.tech, demandeur=self.agent, type_depense="ACHAT", objet="Réactifs", montant_estime=1000, montant_liquide=1000,
                                          statut="PRIS_EN_CHARGE", fournisseur=self.fourn, pris_en_charge_le=AUJ)
        m = DossierDepense.objects.create(exercice=self.ex, direction=self.tech, demandeur=self.agent, type_depense="MISSION", objet="Mission", montant_estime=1000, montant_liquide=1000,
                                          statut="PRIS_EN_CHARGE", pris_en_charge_le=AUJ)
        res = {r["numero"]: r for r in services.controle_dossiers()}
        self.assertEqual(res[d.numero]["manquantes"], ["Facture", "Bon de commande"])
        self.assertTrue(res[m.numero]["conforme"])
        with override_settings(MEDIA_ROOT=MEDIA):
            for t in ("FACTURE", "BON_COMMANDE"):
                PieceDossier.objects.create(dossier=d, type_piece=t, fichier=SimpleUploadedFile("p.pdf", b"x"))
        self.assertTrue({r["numero"]: r for r in services.controle_dossiers()}[d.numero]["conforme"])
        self.assertEqual(self.as_(self.resp).get(API + "controle-dossiers/").status_code, 200)
        self.assertEqual(self.as_(self.acdir).get(API + "dashboard/").status_code, 200)
        self.assertEqual(self.as_(self.agent).get(API + "dashboard/").status_code, 403)
