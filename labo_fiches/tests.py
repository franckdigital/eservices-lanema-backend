import shutil
import tempfile
from datetime import date, timedelta
from decimal import Decimal

from django.contrib.auth.models import User
from django.core.files.uploadedfile import SimpleUploadedFile
from django.core.management import call_command
from django.test import SimpleTestCase, TestCase, override_settings
from django.utils import timezone
from rest_framework.exceptions import ValidationError
from rest_framework.test import APIClient

from clients.models import ClientProfile
from labo_reception import services as reception
from labo_referentiels.models import DomaineAnalyse, LimiteApplicable, Matrice, MethodeAnalyse, ParametreAnalytique, ParametreMethode, UniteMesure, VersionMethode
from laboratoires.models import Laboratoire
from qualite.models import Echantillon, ResultatEssai

from . import moteur, services
from .models import FicheSaisie, GabaritFiche, HistoriqueSaisie

API = "/api/labo/fiches/"
MEDIA = tempfile.mkdtemp()


def staff(username, role):
    u = User.objects.create_user(username, f"{username}@test.ci", "x", first_name=username.capitalize())
    ClientProfile.objects.create(user=u, role=role)
    return u


# Structure d'essai : valeurs fictives, sans portée scientifique
STRUCTURE = {
    "sections": [
        {"titre": "Mesures", "champs": [
            {"code": "temperature", "libelle": "Température", "type": "NOMBRE", "unite": "°C", "min": "15", "max": "30", "obligatoire": True},
            {"code": "mesures", "libelle": "Lectures", "type": "TABLEAU", "lignes": 3, "obligatoire": True, "colonnes": [{"code": "valeur", "libelle": "Valeur", "type": "NOMBRE"}]},
            {"code": "ph_moyen", "libelle": "pH moyen", "type": "CALCUL", "formule": "MOYENNE(mesures.valeur)", "decimales": 1, "parametre": "PH", "unite": ""},
            {"code": "ecart", "libelle": "Étendue", "type": "CALCUL", "formule": "ETENDUE(mesures.valeur)", "decimales": 2},
        ]},
    ],
    "controles": [{"condition": "ecart > 0.5", "message": "Incohérence entre les lectures", "bloquant": False}],
}
JEUX = [{"libelle": "Exemple du cahier des charges", "entrees": {"mesures": [{"valeur": "12.4"}, {"valeur": "12.6"}, {"valeur": "12.5"}]}, "attendus": {"ph_moyen": "12.5", "ecart": "0.20"}}]


class MoteurTests(SimpleTestCase):
    def test_exemple_du_cahier_des_charges(self):
        self.assertEqual(moteur.evaluer("MOYENNE(a; b; c)", {"a": "12,4", "b": 12.6, "c": "12.5"}), Decimal("12.5"))

    def test_fonctions_statistiques(self):
        v = {"m": ["2", "4", "4", "4", "5", "5", "7", "9"]}
        self.assertEqual(moteur.formater(moteur.evaluer("ECART_TYPE(m)", v), 4), "2.1381")
        self.assertEqual(moteur.evaluer("ETENDUE(m)", v), Decimal("7"))
        self.assertEqual(moteur.evaluer("NB(m)", {"m": ["1", None, ""]}), Decimal("1"))
        self.assertEqual(moteur.evaluer("QUADRATIQUE(3; 4)", {}), Decimal("5"))
        self.assertEqual(moteur.evaluer("ECART_RELATIF(9; 11)", {}), Decimal("20"))

    def test_arrondi_demi_superieur_comme_excel(self):
        self.assertEqual(moteur.evaluer("ARRONDI(2,345; 2)", {}), Decimal("2.35"))  # flottant binaire : 2.34
        self.assertEqual(moteur.evaluer("ARRONDI(-2.5; 0)", {}), Decimal("-3"))
        self.assertEqual(moteur.formater(Decimal("0.125"), 2), "0.13")

    def test_operateurs_conditions_et_puissance(self):
        self.assertEqual(moteur.evaluer("2^3 + 10/4 - 1", {}), Decimal("9.5"))
        self.assertEqual(moteur.evaluer("SI(a > 5 ET a <> 7; 1; 0)", {"a": 6}), Decimal("1"))
        self.assertEqual(moteur.evaluer("SI(a = 0; 0; 10 / a)", {"a": 0}), Decimal("0"))  # branche non retenue jamais calculée

    def test_virgule_decimale_dans_un_controle(self):
        v = {"ph_1": "7,02", "ph_2": "7,20"}
        self.assertTrue(moteur.evaluer("ABS(ph_1 - ph_2) > 0,1", v))  # sans point-virgule : 0,1 est un nombre décimal
        self.assertFalse(moteur.evaluer("ABS(ph_1 - ph_2) > 0,5", v))
        self.assertEqual(moteur.evaluer("MAX(1,2)", {}), Decimal("2"))  # dans une fonction, la virgule reste un séparateur (Excel)
        self.assertEqual(moteur.evaluer("ARRONDI(2.345,2)", {}), Decimal("2.35"))

    def test_code_python_refuse(self):
        for f in ("__import__('os').system('dir')", "a.__class__", "(lambda: 1)()", "'texte'", "[1, 2]", "a if a else 1", "open('x')", "a % 2", "a // 2", "True"):
            with self.assertRaises(moteur.ErreurFormule, msg=f):
                moteur.evaluer(f, {"a": 1})

    def test_limites_de_securite(self):
        with self.assertRaises(moteur.ErreurFormule):
            moteur.analyser("1+" * 300 + "1")
        with self.assertRaises(moteur.ErreurCalcul):
            moteur.evaluer("10 ^ 50", {})
        with self.assertRaises(moteur.ErreurCalcul):
            moteur.evaluer("a / b", {"a": 1, "b": 0})
        with self.assertRaises(moteur.ErreurCalcul):
            moteur.evaluer("a + 1", {"a": ""})

    def test_references_et_ordre(self):
        self.assertEqual(moteur.references("MOYENNE(t.v) * f + ARRONDI(x; 2)"), {"t.v", "f", "x"})
        self.assertEqual(moteur.ordre_calcul({"c": "b * 2", "b": "a + 1"}), ["b", "c"])
        with self.assertRaises(moteur.ErreurFormule):
            moteur.ordre_calcul({"a": "b + 1", "b": "a + 1"})

    def test_traduction_excel(self):
        t = moteur.traduire_excel("=ROUND(AVERAGE(B2:B4);2)*$C$1+VLOOKUP(A1;D:E;2)")
        self.assertTrue(t["proposition"].startswith("ARRONDI(MOYENNE(B2:B4) ; 2)*C1"))
        self.assertIn("B2:B4", t["cellules"])
        self.assertEqual(t["inconnues"], ["VLOOKUP"])


@override_settings(MEDIA_ROOT=MEDIA)
class Base(TestCase):
    @classmethod
    def setUpTestData(cls):
        call_command("setup_labo_referentiels", verbosity=0)
        cls.redacteur = staff("redacteur", "GESTIONNAIRE")
        cls.valideur = staff("valideur", "GESTIONNAIRE")
        cls.tech = staff("tech1", "TECHNICIEN")
        cls.tech2 = staff("tech2", "TECHNICIEN")
        cls.rec = staff("reception", "RECEPTION")
        cls.eau = Laboratoire.objects.get_or_create(code="LEE", defaults={"nom": "Service des eaux et environnement", "direction": "DEA"})[0]
        cls.matrice = Matrice.objects.get(code="EAUX_PROPRES")
        cls.ph = ParametreAnalytique.objects.get(code="PH")
        cls.methode = MethodeAnalyse.objects.create(code="M-PH", intitule="pH des eaux", domaine=DomaineAnalyse.objects.get(code="PHYS"), accreditee=True)
        vm = VersionMethode.objects.create(methode=cls.methode, numero=1, statut="VALIDEE", date_effet=date(2026, 1, 1), redigee_par=cls.redacteur)
        ParametreMethode.objects.create(version=vm, parametre=cls.ph, plage_min=Decimal("0"), plage_max=Decimal("14"))
        LimiteApplicable.objects.create(parametre=cls.ph, matrice=cls.matrice, type_limite="PLAGE", valeur_min=Decimal("6.5"), valeur_max=Decimal("8.5"), reference_texte="Limite fictive d'essai",
                                        date_effet=date(2026, 1, 1), statut="VALIDEE")

    @classmethod
    def tearDownClass(cls):
        super().tearDownClass()
        shutil.rmtree(MEDIA, ignore_errors=True)

    def setUp(self):
        self.c = APIClient()

    def as_(self, u):
        self.c.force_authenticate(u)
        return self.c

    def gabarit(self, structure=STRUCTURE, jeux=JEUX, valider=True, **kw):
        g = services.creer_gabarit({"code": kw.pop("code", "FT-PH"), "titre": "Détermination du pH", "categorie": "PH", "methode": self.methode.pk, "structure": structure, **kw}, self.redacteur)
        v = g.versions.get()
        services.modifier_version(v, self.redacteur, {"jeux_test": jeux})
        if valider:
            services.soumettre_version(v, self.redacteur)
            services.valider_version(v, self.valideur)
        return g

    def analyse_en_cours(self, technicien=None):
        e = Echantillon.objects.create(designation="Eau de forage", type_echantillon="Eau", date_reception=timezone.localdate())
        from labo_reception.models import ReceptionEchantillon

        ReceptionEchantillon.objects.create(echantillon=e, matrice=self.matrice, receptionnaire=self.rec)
        a = reception.ajouter_analyse(e, self.redacteur, {"methode": self.methode, "service": self.eau})
        reception.programmer(a, self.redacteur, technicien or self.tech, self.eau, timezone.localdate(), delai_jours_ouvres=2)
        return reception.demarrer(a, technicien or self.tech)

    def mesures(self, *vals):
        return {"temperature": "21", "mesures": [{"valeur": v} for v in vals]}


class StructureEtVersionsTests(Base):
    def test_structure_controlee(self):
        mauvaise = {"sections": [{"titre": "S", "champs": [
            {"code": "x", "libelle": "X", "type": "NOMBRE"}, {"code": "x", "libelle": "Doublon", "type": "NOMBRE"},
            {"code": "lambda", "libelle": "Réservé", "type": "NOMBRE"}, {"code": "c", "libelle": "C", "type": "CALCUL", "formule": "x + inconnu"},
            {"code": "d", "libelle": "D", "type": "CALCUL", "formule": "__import__('os')"}, {"code": "e", "libelle": "E", "type": "CHOIX", "choix": ["seul"]},
            {"code": "f", "libelle": "F", "type": "NOMBRE", "parametre": "INEXISTANT"}]}]}
        with self.assertRaises(ValidationError) as ctx:
            services.valider_structure(mauvaise)
        texte = " ".join(ctx.exception.detail["structure"])
        for attendu in ("déjà utilisé", "réservé", "inconnu n'est pas un champ", "Fonction inconnue", "deux choix", "INEXISTANT"):
            self.assertIn(attendu, texte)
        boucle = {"sections": [{"titre": "S", "champs": [{"code": "a", "libelle": "A", "type": "CALCUL", "formule": "b + 1"}, {"code": "b", "libelle": "B", "type": "CALCUL", "formule": "a + 1"}]}]}
        with self.assertRaisesMessage(ValidationError, "Boucle"):
            services.valider_structure(boucle)

    def test_jeux_de_test_obligatoires_et_verifies(self):
        g = self.gabarit(jeux=[], valider=False)
        v = g.versions.get()
        with self.assertRaisesMessage(ValidationError, "au moins un jeu de test"):
            services.soumettre_version(v, self.redacteur)
        faux = [{"libelle": "Faux", "entrees": JEUX[0]["entrees"], "attendus": {"ph_moyen": "12.6", "ecart": "0.20"}}]
        services.modifier_version(v, self.redacteur, {"jeux_test": faux})
        with self.assertRaisesMessage(ValidationError, "pas tous vérifiés"):
            services.soumettre_version(v, self.redacteur)
        detail = v.resultats_tests["cas"][0]["details"][0]
        self.assertEqual((detail["obtenu"], detail["ok"]), ("12.5", False))
        partiel = [{"libelle": "Partiel", "entrees": JEUX[0]["entrees"], "attendus": {"ph_moyen": "12.5"}}]
        services.modifier_version(v, self.redacteur, {"jeux_test": partiel})
        with self.assertRaisesMessage(ValidationError, "manquant : Étendue"):
            services.soumettre_version(v, self.redacteur)
        services.modifier_version(v, self.redacteur, {"jeux_test": JEUX})
        services.soumettre_version(v, self.redacteur)
        self.assertTrue(v.resultats_tests["ok"])

    def test_validation_par_un_autre_et_remplacement(self):
        g = self.gabarit(valider=False)
        v1 = g.versions.get()
        services.soumettre_version(v1, self.redacteur)
        with self.assertRaisesMessage(ValidationError, "autre personne"):
            services.valider_version(v1, self.redacteur)
        services.valider_version(v1, self.valideur)
        with self.assertRaisesMessage(ValidationError, "brouillon"):
            services.modifier_version(v1, self.redacteur, {"motif": "x"})
        v2 = services.nouvelle_version(g, self.redacteur, "Ajout d'une lecture")
        self.assertEqual((v2.numero, v2.structure, v2.jeux_test), (2, v1.structure, v1.jeux_test))
        with self.assertRaisesMessage(ValidationError, "déjà en cours"):
            services.nouvelle_version(g, self.redacteur)
        services.soumettre_version(v2, self.redacteur)
        services.valider_version(v2, self.valideur)
        v1.refresh_from_db()
        self.assertEqual((v1.statut, g.version_validee()), ("OBSOLETE", v2))

    def test_le_sous_directeur_valide_une_fiche_sans_la_concevoir(self):
        sd = staff("sd", "SOUS_DIRECTEUR")
        g = self.gabarit(valider=False)
        v = g.versions.get()
        services.soumettre_version(v, self.redacteur)
        self.assertEqual(self.as_(sd).post(API + f"versions/{v.pk}/tester/", format="json").status_code, 403)  # il ne conçoit pas
        r = self.as_(sd).post(API + f"versions/{v.pk}/valider/", format="json")
        self.assertEqual(r.status_code, 200, getattr(r, "data", None))
        v.refresh_from_db()
        self.assertEqual(v.statut, "VALIDEE")

    def test_api_conception_et_droits(self):
        r = self.as_(self.tech).post(API + "gabarits/", {"code": "FT-X", "titre": "X"}, format="json")
        self.assertEqual(r.status_code, 403)
        r = self.as_(self.redacteur).post(API + "gabarits/", {"code": "ft-x", "titre": "Pesée", "categorie": "PESEE"}, format="json")
        self.assertEqual((r.status_code, r.data["code"]), (201, "FT-X"))
        vid = r.data["versions"][0]["id"]
        r = self.c.patch(API + f"versions/{vid}/", {"structure": STRUCTURE, "jeux_test": JEUX}, format="json")
        self.assertEqual(r.status_code, 200, r.data)
        r = self.c.post(API + f"versions/{vid}/apercu/", {"valeurs": self.mesures("7.0", "7.2")}, format="json")
        self.assertEqual(r.data["calculs"]["ph_moyen"]["valeur"], "7.1")
        self.c.post(API + f"versions/{vid}/soumettre/", format="json")
        self.assertEqual(self.as_(self.tech).post(API + f"versions/{vid}/valider/", format="json").status_code, 403)
        r = self.as_(self.valideur).post(API + f"versions/{vid}/valider/", format="json")
        self.assertEqual(r.data["statut"], "VALIDEE")
        r = self.as_(self.tech).get(API + "gabarits/")
        self.assertEqual((r.status_code, r.data[0]["version_validee"]), (200, 1))

    def test_api_formules(self):
        r = self.as_(self.redacteur).post(API + "formules/verifier/", {"formule": "MOYENNE(a; b)", "valeurs": {"a": "1", "b": "2"}}, format="json")
        self.assertEqual((r.data["valide"], r.data["references"], r.data["resultat"]), (True, ["a", "b"], "1.5"))
        r = self.c.post(API + "formules/verifier/", {"formule": "eval('1')"}, format="json")
        self.assertFalse(r.data["valide"])
        r = self.c.post(API + "formules/traduire/", {"formule": "=AVERAGE(B2:B4)"}, format="json")
        self.assertEqual(r.data["proposition"], "MOYENNE(B2:B4)")


class SaisieTests(Base):
    def test_fiche_liee_a_une_analyse_en_cours_et_a_la_version(self):
        g = self.gabarit()
        a = self.analyse_en_cours()
        f = services.creer_fiche(self.tech, g, a)
        self.assertRegex(f.numero, r"^FT-\d{4}-\d{4}$")
        self.assertEqual((f.version, f.technicien, f.echantillon), (g.version_validee(), self.tech, a.echantillon))
        reception.terminer(a, self.tech)
        with self.assertRaisesMessage(ValidationError, "analyse en cours"):
            services.creer_fiche(self.tech, g, a)
        brouillon = self.gabarit(code="FT-BROUILLON", valider=False)
        with self.assertRaisesMessage(ValidationError, "aucune version validée"):
            services.creer_fiche(self.tech, brouillon, None)

    def test_saisie_calculs_historique_et_controles(self):
        f = services.creer_fiche(self.tech, self.gabarit(), self.analyse_en_cours())
        self.assertIn("Température : valeur manquante.", [x["message"] for x in f.anomalies])
        services.enregistrer(f, self.tech, {"temperature": "35", "mesures": [{"valeur": "7,0"}, {"valeur": "7.8"}]})
        self.assertEqual((f.calculs["ph_moyen"]["valeur"], f.calculs["ph_moyen"]["brut"], f.calculs["ph_moyen"]["formule"]), ("7.4", "7.4", "MOYENNE(mesures.valeur)"))
        messages = [x["message"] for x in f.anomalies]
        self.assertIn("Incohérence entre les lectures", messages)
        self.assertTrue(any("supérieur au maximum" in m for m in messages))
        self.assertEqual(f.conformites["ph_moyen"]["conforme"], True)
        self.assertIn("6.5 à 8.5", f.conformites["ph_moyen"]["specification"])
        self.assertEqual(f.valeurs["mesures"][0]["valeur"], "7.0")
        h = HistoriqueSaisie.objects.filter(fiche=f, type_evenement="SAISIE")
        self.assertEqual({x.champ for x in h}, {"temperature", "mesures"})
        self.assertEqual(h.first().auteur, self.tech)
        with self.assertRaisesMessage(ValidationError, "n'est pas un nombre"):
            services.enregistrer(f, self.tech, {"temperature": "vingt"})

    def test_soumission_publie_les_resultats_et_correction_tracee(self):
        a = self.analyse_en_cours()
        f = services.creer_fiche(self.tech, self.gabarit(), a)
        with self.assertRaises(ValidationError) as ctx:
            services.soumettre(f, self.tech)
        self.assertIn("Température : valeur manquante.", ctx.exception.detail["anomalies"])
        services.enregistrer(f, self.tech, self.mesures("9.0", "9.2"))
        services.soumettre(f, self.tech, terminer_analyse=True)
        r = ResultatEssai.objects.get(echantillon=a.echantillon)
        self.assertEqual((r.parametre, r.resultat, r.conforme, r.accredite, r.methode, r.laboratoire), (self.ph.libelle, "9.1", False, True, "M-PH", self.eau))
        a.refresh_from_db()
        self.assertEqual((f.statut, a.statut), ("SOUMISE", "TERMINEE"))
        with self.assertRaisesMessage(ValidationError, "plus modifiable"):
            services.enregistrer(f, self.tech, {"temperature": "22"})
        with self.assertRaisesMessage(ValidationError, "motif"):
            services.reouvrir(f, self.tech, "")
        services.reouvrir(f, self.tech, "Erreur de transcription de la 2e lecture")
        services.enregistrer(f, self.tech, {"mesures": [{"valeur": "7.0"}, {"valeur": "7.2"}]})
        services.soumettre(f, self.tech)
        r.refresh_from_db()
        self.assertEqual((r.resultat, r.conforme, ResultatEssai.objects.filter(echantillon=a.echantillon).count()), ("7.1", True, 1))
        corr = HistoriqueSaisie.objects.get(fiche=f, type_evenement="CORRECTION")
        self.assertEqual((corr.motif, corr.ancienne[1]["valeur"], corr.nouvelle[1]["valeur"]), ("Erreur de transcription de la 2e lecture", "9.2", "7.2"))

    def test_seul_le_technicien_ou_un_responsable_modifie(self):
        f = services.creer_fiche(self.tech, self.gabarit(), self.analyse_en_cours())
        with self.assertRaisesMessage(ValidationError, "technicien de la fiche"):
            services.enregistrer(f, self.tech2, {"temperature": "20"})
        services.enregistrer(f, self.valideur, {"temperature": "20"})
        r = self.as_(self.rec).patch(API + f"fiches/{f.pk}/", {"valeurs": {"temperature": "21"}}, format="json")
        self.assertEqual(r.status_code, 403)

    def test_equipement_et_reactif_controles(self):
        from metrologie.models import Equipement
        from stock.models import Article, Lot

        eq = Equipement.objects.create(code="PH-01", designation="pH-mètre", date_prochain_etalonnage=timezone.localdate() - timedelta(days=3))
        art = Article.objects.create(reference_interne="TAMPON-7", designation="Solution tampon pH 7")
        lot = Lot.objects.create(article=art, numero_lot="L1", quantite_restante=1, date_peremption=timezone.localdate() - timedelta(days=1))
        structure = {"sections": [{"titre": "Moyens", "champs": [{"code": "phmetre", "libelle": "pH-mètre", "type": "EQUIPEMENT"}, {"code": "tampon", "libelle": "Tampon", "type": "REACTIF"}]}]}
        f = services.creer_fiche(self.tech, self.gabarit(structure=structure, jeux=[], code="FT-MOYENS"), None)
        services.enregistrer(f, self.tech, {"phmetre": eq.pk, "tampon": lot.pk})
        messages = " ".join(x["message"] for x in f.anomalies)
        self.assertIn("étalonnage échu", messages)
        self.assertIn("périmé", messages)

    def test_api_saisie_complete(self):
        g = self.gabarit()
        a = self.analyse_en_cours()
        r = self.as_(self.tech).get(API + f"analyses/{a.pk}/")
        self.assertEqual([x["code"] for x in r.data["gabarits"]], ["FT-PH"])
        r = self.c.post(API + "fiches/", {"gabarit": g.pk, "analyse": a.pk}, format="json")
        self.assertEqual(r.status_code, 201, r.data)
        fid = r.data["id"]
        r = self.c.post(API + f"fiches/{fid}/calculer/", {"valeurs": self.mesures("7", "8")}, format="json")
        self.assertEqual(r.data["calculs"]["ph_moyen"]["valeur"], "7.5")
        self.assertEqual(FicheSaisie.objects.get(pk=fid).valeurs, {})  # aperçu : rien d'enregistré
        r = self.c.patch(API + f"fiches/{fid}/", {"valeurs": self.mesures("7", "7.2"), "observations": "RAS"}, format="json")
        self.assertEqual(r.status_code, 200)
        img = SimpleUploadedFile("photo.jpg", b"\xff\xd8\xff" + b"0" * 64, content_type="image/jpeg")
        r = self.c.post(API + f"fiches/{fid}/pieces/", {"fichier": img, "legende": "Flacon"}, format="multipart")
        self.assertEqual((r.status_code, len(r.data["pieces"])), (201, 1))
        r = self.c.post(API + f"fiches/{fid}/pieces/", {"fichier": SimpleUploadedFile("x.exe", b"MZ")}, format="multipart")
        self.assertEqual(r.status_code, 400)
        r = self.c.post(API + f"fiches/{fid}/soumettre/", {}, format="json")
        self.assertEqual((r.status_code, r.data["statut"]), (200, "SOUMISE"))
        r = self.c.get(API + f"fiches/{fid}/")
        self.assertTrue({"CREATION", "SAISIE", "PIECE", "SOUMISSION"} <= {h["type"] for h in r.data["historique"]})
        self.assertEqual(self.c.get(API + "fiches/?mes=1").data[0]["numero"], r.data["numero"])


STRUCTURE_COND = {"sections": [{"titre": "Mesure", "champs": [
    {"code": "lecture", "libelle": "Lecture", "type": "NOMBRE", "obligatoire": True, "unite": "µS/cm"},
    {"code": "facteur", "libelle": "Facteur de correction", "type": "NOMBRE", "obligatoire": True},
    {"code": "conductivite", "libelle": "Conductivité corrigée", "type": "CALCUL", "formule": "lecture * facteur", "decimales": 0, "parametre": "CONDUCTIVITE", "unite": "µS/cm"}]}], "controles": []}
JEUX_COND = [{"libelle": "Cas fictif", "entrees": {"lecture": "500", "facteur": "1.02"}, "attendus": {"conductivite": "510"}}]


class FicheTraitementTests(Base):
    @classmethod
    def setUpTestData(cls):
        super().setUpTestData()
        cls.m_cond = MethodeAnalyse.objects.create(code="M-COND", intitule="Conductivité", domaine=DomaineAnalyse.objects.get(code="PHYS"))
        vm = VersionMethode.objects.create(methode=cls.m_cond, numero=1, statut="VALIDEE", date_effet=date(2026, 1, 1), redigee_par=cls.redacteur)
        ParametreMethode.objects.create(version=vm, parametre=ParametreAnalytique.objects.get(code="CONDUCTIVITE"))

    def gabarit_cond(self):
        g = services.creer_gabarit({"code": "FT-COND", "titre": "Conductivité", "categorie": "PHYSICOCHIMIE", "methode": self.m_cond.pk, "service": self.eau.pk, "structure": STRUCTURE_COND}, self.redacteur)
        v = g.versions.get()
        services.modifier_version(v, self.redacteur, {"jeux_test": JEUX_COND})
        services.soumettre_version(v, self.redacteur)
        services.valider_version(v, self.valideur)
        return g

    def test_plusieurs_parametres_dans_une_fiche_de_traitement(self):
        from . import traitement as trt

        g_ph, g_cond = self.gabarit(), self.gabarit_cond()
        a = self.analyse_en_cours()
        f1 = services.creer_fiche(self.tech, g_ph, a)
        t = f1.traitement
        self.assertRegex(t.numero, r"^TRT-\d{4}-\d{4}$")
        self.assertEqual((t.echantillon, t.service), (a.echantillon, self.eau))
        self.assertEqual([x["deja"] for x in trt.catalogue(t) if x["gabarit"] == g_ph.pk], [True])
        # ajout d'un paramètre : l'analyse de conductivité est créée, programmée et démarrée automatiquement
        f2 = trt.ajouter_parametre(t, self.tech, g_cond)
        self.assertEqual((f2.traitement, f2.analyse.statut, f2.analyse.methode, f2.analyse.technicien), (t, "EN_COURS", self.m_cond, self.tech))
        self.assertTrue(f2.analyse.essai_id)
        with self.assertRaisesMessage(ValidationError, "figure déjà"):
            trt.ajouter_parametre(t, self.tech, g_cond)
        services.enregistrer(f1, self.tech, self.mesures("7.0", "7.2"))
        services.enregistrer(f2, self.tech, {"lecture": "500", "facteur": "1,02"})
        self.assertEqual(f2.calculs["conductivite"]["valeur"], "510")
        services.soumettre(f1, self.tech)
        t.refresh_from_db()
        self.assertEqual(t.statut, "EN_COURS")
        services.soumettre(f2, self.tech)
        t.refresh_from_db()
        self.assertEqual(t.statut, "SOUMISE")
        self.assertEqual(ResultatEssai.objects.filter(echantillon=a.echantillon).count(), 2)
        services.reouvrir(f2, self.tech, "Facteur erroné")
        t.refresh_from_db()
        self.assertEqual(t.statut, "EN_COURS")

    def test_telechargements_pdf_et_excel(self):
        from io import BytesIO

        from openpyxl import load_workbook

        from . import exports

        f = services.creer_fiche(self.tech, self.gabarit(), self.analyse_en_cours())
        services.enregistrer(f, self.tech, self.mesures("7.0", "7.2"))
        t = f.traitement
        self.assertTrue(exports.pdf(t).startswith(b"%PDF"))
        self.assertTrue(exports.pdf(t, vierge=True).startswith(b"%PDF"))
        self.assertTrue(exports.pdf(version=f.version, vierge=True).startswith(b"%PDF"))
        wb = load_workbook(BytesIO(exports.excel(t)))
        self.assertEqual(wb.sheetnames, ["Synthèse", "1 FT-PH"])
        synthese = [[c.value for c in r] for r in wb["Synthèse"].iter_rows()]
        self.assertIn([self.ph.libelle, "7.1", None, "6.5 à 8.5 - Limite fictive d'essai", "Conforme", f.numero, "En cours de saisie"], synthese)
        bloc = [[c.value for c in r] for r in wb["1 FT-PH"].iter_rows()]
        self.assertIn([2, 7.2, None, None, None, None], bloc)  # lectures brutes en nombres
        self.assertTrue(any(r[0] == "pH moyen" and r[1] == 7.1 and r[3] == "= MOYENNE(mesures.valeur)" for r in bloc))

    def test_api_traitement(self):
        g_ph, g_cond = self.gabarit(), self.gabarit_cond()
        a = self.analyse_en_cours()
        r = self.as_(self.tech).post(API + "traitements/", {"echantillon": a.echantillon.pk}, format="json")
        self.assertEqual((r.status_code, r.data["nb_parametres"]), (201, 0))
        tid = r.data["id"]
        self.assertEqual(self.c.post(API + "traitements/", {"echantillon": a.echantillon.pk}, format="json").data["id"], tid)  # une seule fiche ouverte par échantillon
        self.assertEqual({x["gabarit"] for x in self.c.get(API + f"traitements/{tid}/parametres/").data}, {g_ph.pk, g_cond.pk})
        for g in (g_ph, g_cond):
            r = self.c.post(API + f"traitements/{tid}/parametres/", {"gabarit": g.pk}, format="json")
            self.assertEqual(r.status_code, 201, r.data)
        self.assertEqual([x["gabarit_code"] for x in r.data["fiches"]], ["FT-PH", "FT-COND"])
        scan = SimpleUploadedFile("paillasse.pdf", b"%PDF-1.4 scan", content_type="application/pdf")
        r = self.c.post(API + f"traitements/{tid}/pieces/", {"fichier": scan, "type_piece": "PAILLASSE"}, format="multipart")
        self.assertEqual((r.status_code, r.data["pieces"][0]["type"], r.data["nb_scans"]), (201, "PAILLASSE", 1))
        self.assertEqual(self.c.post(API + f"traitements/{tid}/pieces/", {"fichier": SimpleUploadedFile("x.exe", b"MZ")}, format="multipart").status_code, 400)
        r = self.c.get(API + f"traitements/{tid}/pdf/?vierge=1")
        self.assertEqual((r.status_code, r["Content-Type"]), (200, "application/pdf"))
        self.assertIn("-vierge.pdf", r["Content-Disposition"])
        r = self.c.get(API + f"traitements/{tid}/excel/")
        self.assertEqual(r.status_code, 200)
        self.assertEqual(self.c.get(API + "traitements/?q=" + a.echantillon.code_echantillon).data[0]["nb_parametres"], 2)
        self.assertEqual(self.as_(self.rec).get(API + f"traitements/{tid}/").status_code, 403)  # réservé au laboratoire (essais.view)
