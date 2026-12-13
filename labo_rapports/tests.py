import re
from decimal import Decimal

from django.core.management import call_command
from rest_framework.exceptions import ValidationError

from labo_circuit import services as circuit_labo
from labo_circuit.models import ValidationResultats
from labo_circuit.tests import CircuitBase, signer
from qualite.models import ResultatEssai

from . import services
from .models import ModeleRapport, Releve

API = "/api/labo/rapports/"


def nb_pages(pdf):
    return len(re.findall(rb"/Type /Page[^s]", pdf))


class CriteresTests(CircuitBase):
    def test_lecture_des_criteres_du_formulaire(self):
        self.assertEqual(services.lire_critere("≤15"), ("MAX", None, Decimal("15")))
        self.assertEqual(services.lire_critere("≤ 0,2"), ("MAX", None, Decimal("0.2")))
        self.assertEqual(services.lire_critere("≥ 2"), ("MIN", Decimal("2"), None))
        self.assertEqual(services.lire_critere("6,5-8,5"), ("PLAGE", Decimal("6.5"), Decimal("8.5")))
        self.assertEqual(services.lire_critere("Pas de critère")[0], "AUCUN")
        self.assertEqual(services.lire_critere("Pas de crirère")[0], "AUCUN")  # coquille du formulaire tolérée
        self.assertEqual(services.lire_critere("Absence dans 100 ml")[0], "TEXTE")

    def test_conformite(self):
        class L:
            critere_type, critere_min, critere_max = "MAX", None, Decimal("15")

        self.assertTrue(services.conformite("5", L))
        self.assertFalse(services.conformite("72", L))
        self.assertTrue(services.conformite("<2", L))
        L.critere_type, L.critere_min, L.critere_max = "PLAGE", Decimal("6.5"), Decimal("8.5")
        self.assertFalse(services.conformite("8,6", L))
        self.assertIsNone(services.conformite("trouble", L))


class RapportLeeTests(CircuitBase):
    def setUp(self):
        super().setUp()
        call_command("setup_modele_rapport_lee", verbosity=0)
        self.modele = ModeleRapport.objects.get(service=self.eau)

    def releve(self, nb_echantillons=1):
        f, e = self.fet()
        if nb_echantillons > 1:
            from qualite.models import Echantillon
            from django.utils import timezone

            for i in range(nb_echantillons - 1):
                x = Echantillon.objects.create(designation=f"Point {i}", date_reception=timezone.localdate(), demande=f.demande, fiche=f)
                x.laboratoires.add(self.eau)
        suivi = f.suivis_labo.get()
        return services.creer_releve(suivi, self.tech), f, e

    def test_modele_installe_depuis_le_formulaire(self):
        self.assertEqual((self.modele.code_document, self.modele.version, self.modele.lignes.count(), self.modele.lignes.filter(actif=True).count()), ("EN 001-PG 019", "07", 44, 36))
        ph = self.modele.lignes.get(code="ph")
        self.assertEqual((ph.critere_type, ph.critere_min, ph.critere_max, ph.accredite, ph.methode), ("PLAGE", Decimal("6.5"), Decimal("8.5"), True, "ISO 10523 v2008"))
        turb = self.modele.lignes.get(code="turbidite")
        self.assertEqual((turb.critere_type, turb.critere_min, turb.critere_max), ("MAX", None, Decimal("5")))
        self.assertTrue(self.modele.lignes.get(code="temp_ph").secondaire)
        self.assertEqual(list(self.modele.signataires.values_list("nom", flat=True))[0], "YAO Kouakou Laurent")
        call_command("setup_modele_rapport_lee", verbosity=0)  # relançable
        self.assertEqual(self.modele.lignes.count(), 44)

    def test_grille_saisie_conformite_et_reprise_des_fiches(self):
        r, f, e = self.releve()
        self.assertEqual((r.colonnes.count(), r.lignes.count(), r.colonnes.get().reference), (1, 36, e.code_echantillon))
        col = r.colonnes.get()
        ResultatEssai.objects.create(echantillon=e, laboratoire=self.eau, parametre="pH", resultat="7.8")
        self.assertEqual(services.reprendre_fiches(r), 1)
        ph = r.lignes.get(code="ph")
        self.assertEqual((ph.valeurs[str(col.pk)]["valeur"], ph.valeurs[str(col.pk)]["source"], ph.valeurs[str(col.pk)]["conforme"]), ("7.8", "FICHE", True))
        for code, v, attendu in (("turbidite", "10.91", False), ("couleur", "<2", True), ("residu_sec", "39.20", None)):
            services.saisir(r, self.tech, r.lignes.get(code=code), col, v)
            self.assertEqual(r.lignes.get(code=code).valeurs[str(col.pk)]["conforme"], attendu, code)
        services.saisir(r, self.tech, r.lignes.get(code="turbidite"), col, "")
        self.assertNotIn(str(col.pk), r.lignes.get(code="turbidite").valeurs)  # cellule vidée

    def test_calculs_dynamiques(self):
        r, f, e = self.releve()
        col = r.colonnes.get()
        tac = r.lignes.get(code="tac")
        services.saisir(r, self.tech, tac, col, "6.46")
        # valeur calculée à partir d'un autre paramètre (formule de démonstration, à fixer par le laboratoire)
        services.enregistrer_ligne_releve(r, self.tech, {"mode": "CALCUL", "formule": "tac * 12.2", "decimales": 2}, r.lignes.get(code="hydrogenocarbonate"))
        self.assertEqual(r.lignes.get(code="hydrogenocarbonate").valeurs[str(col.pk)]["valeur"], "78.81")
        # valeur calculée à partir de valeurs brutes propres à la ligne
        rs = r.lignes.get(code="residu_sec")
        services.enregistrer_ligne_releve(r, self.tech, {"mode": "CALCUL", "entrees": [{"code": "m1", "libelle": "Capsule vide"}, {"code": "m2", "libelle": "Capsule + résidu"},
                                                                                         {"code": "v", "libelle": "Volume (ml)"}], "formule": "(m2 - m1) * 1000000 / v", "decimales": 2}, rs)
        services.saisir(r, self.tech, r.lignes.get(code="residu_sec"), col, entrees={"m1": "50.1234", "m2": "50.1273", "v": "100"})
        self.assertEqual(r.lignes.get(code="residu_sec").valeurs[str(col.pk)]["valeur"], "39.00")
        services.saisir(r, self.tech, tac, col, "7")
        self.assertEqual(r.lignes.get(code="hydrogenocarbonate").valeurs[str(col.pk)]["valeur"], "85.40")  # recalcul en chaîne
        with self.assertRaisesMessage(ValidationError, "utilise ce paramètre"):
            services.supprimer_ligne_releve(r, r.lignes.get(code="tac"))
        with self.assertRaisesMessage(ValidationError, "Boucle"):
            services.enregistrer_ligne_releve(r, self.tech, {"mode": "CALCUL", "formule": "hydrogenocarbonate / 12.2"}, r.lignes.get(code="tac"))
        with self.assertRaisesMessage(ValidationError, "ni une valeur brute"):
            services.enregistrer_ligne_releve(r, self.tech, {"mode": "CALCUL", "formule": "inconnu * 2"}, r.lignes.get(code="carbonate"))
        with self.assertRaisesMessage(ValidationError, "n'est pas un nombre"):
            services.saisir(r, self.tech, r.lignes.get(code="residu_sec"), col, entrees={"m1": "abc"})

    def test_lignes_et_colonnes_modifiables(self):
        r, f, e = self.releve()
        services.supprimer_ligne_releve(r, r.lignes.get(code="mercure"))
        services.enregistrer_ligne_releve(r, self.tech, {"depuis_modele": self.modele.lignes.get(code="nitrate").pk})
        services.enregistrer_ligne_releve(r, self.tech, {"code": "odeur_test", "libelle": "Odeur", "unite": "", "critere_texte": "Absence"})
        self.assertEqual((r.lignes.count(), r.lignes.get(code="nitrate").critere_texte, r.lignes.get(code="odeur_test").critere_type), (37, "≤50", "TEXTE"))
        with self.assertRaisesMessage(ValidationError, "déjà"):
            services.enregistrer_ligne_releve(r, self.tech, {"code": "ph", "libelle": "pH bis"})
        c2 = services.enregistrer_colonne(r, {"reference": "E1659/26", "descriptif": "CENTRE SODECI", "localisation": "N 07°03.322 W 003°58.245"})
        services.saisir(r, self.tech, r.lignes.get(code="ph"), c2, "7.9")
        services.enregistrer_colonne(r, {"conclusion": "Conforme aux critères"}, c2)
        ids = list(r.colonnes.values_list("pk", flat=True))
        services.reordonner(r.colonnes.all(), list(reversed(ids)))
        self.assertEqual(r.colonnes.first().reference, "E1659/26")
        services.supprimer_colonne(r, c2)
        self.assertNotIn(str(c2.pk), r.lignes.get(code="ph").valeurs)
        # le modèle du service reste inchangé par les modifications du relevé
        self.assertTrue(self.modele.lignes.filter(code="mercure").exists())

    def test_finalisation_validation_et_rapport(self):
        r, f, e = self.releve(nb_echantillons=5)
        cols = list(r.colonnes.all())
        with self.assertRaisesMessage(ValidationError, "transcription"):
            services.finaliser(r, self.tech, False)
        with self.assertRaisesMessage(ValidationError, "Aucun résultat"):
            services.finaliser(r, self.tech, True)
        for i, c in enumerate(cols):
            services.saisir(r, self.tech, r.lignes.get(code="ph"), c, f"7.{i}")
            services.saisir(r, self.tech, r.lignes.get(code="turbidite"), c, "4.43" if i else "10.91")
        services.finaliser(r, self.tech, True)
        self.assertEqual(ResultatEssai.objects.filter(echantillon=e, laboratoire=self.eau).count(), 2)
        self.assertFalse(ResultatEssai.objects.get(echantillon=e, parametre="Turbidité").conforme)
        with self.assertRaisesMessage(ValidationError, "finalisé"):
            services.saisir(r, self.tech, r.lignes.get(code="ph"), cols[0], "8")
        # circuit de validation : le relevé finalisé vaut préparation, puis verrouille la grille
        v = ValidationResultats.objects.get(suivi=r.suivi)
        self.assertTrue(circuit_labo.preparation(v)["pret"])
        for u in (self.tech, self.valideur, self.sd):
            signer(u)
        circuit_labo.soumettre(v, self.tech)
        with self.assertRaisesMessage(ValidationError, "renvoi du chef"):
            services.rouvrir(r, self.tech)
        circuit_labo.verifier(v, self.valideur)
        circuit_labo.valider(v, self.sd, "RECEPTION")
        # rapport : page de garde + 2 pages de résultats (5 échantillons, 4 par page)
        from qualite import circuit
        from qualite.pdf_circuit import rapport_pdf

        f.refresh_from_db()
        circuit.recevoir_resultats(f, self.rec)
        rap = f.rapports.get()
        contenu = rapport_pdf(rap)
        self.assertTrue(contenu.startswith(b"%PDF"))
        # page de garde + 2 pages de résultats (4 échantillons par page) + éventuellement la conclusion et les signatures
        self.assertIn(nb_pages(contenu), (3, 4))

    def test_api_et_droits(self):
        f, e = self.fet()
        suivi = f.suivis_labo.get()
        self.assertEqual(self.as_(self.tech).patch(API + f"modeles/{self.modele.pk}/", {"version": "08"}, format="json").status_code, 403)
        r = self.as_(self.valideur).post(API + f"modeles/{self.modele.pk}/lignes/", {"code": "e_coli_test", "libelle": "Escherichia coli", "unite": "UFC/100 ml", "critere_texte": "≤0"}, format="json")
        self.assertEqual((r.status_code, r.data["lignes"][-1]["critere_type"]), (200, "MAX"))
        self.assertEqual(self.c.delete(API + f"modeles/{self.modele.pk}/lignes/{r.data['lignes'][-1]['id']}/").status_code, 200)
        self.assertEqual(self.as_(self.rec).post(API + "releves/", {"suivi": suivi.pk}, format="json").status_code, 403)
        r = self.as_(self.tech).post(API + "releves/", {"suivi": suivi.pk}, format="json")
        self.assertEqual(r.status_code, 201)
        rid, col = r.data["id"], r.data["colonnes"][0]["id"]
        ligne = next(x for x in r.data["lignes"] if x["code"] == "couleur")
        r = self.c.post(API + f"releves/{rid}/cellule/", {"ligne": ligne["id"], "colonne": col, "saisie": "72"}, format="json")
        cell = next(x for x in r.data["lignes"] if x["code"] == "couleur")["valeurs"][str(col)]
        self.assertEqual((cell["valeur"], cell["conforme"]), ("72", False))
        self.assertEqual([x["statut"] for x in self.c.get(API + "releves/").data], ["En cours de saisie"])
        r = self.c.get(API + f"releves/{rid}/apercu/")
        self.assertEqual((r.status_code, r["Content-Type"]), (200, "application/pdf"))
        self.assertEqual(Releve.objects.count(), 1)
