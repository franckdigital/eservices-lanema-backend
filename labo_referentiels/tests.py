import io
import shutil
import tempfile
import zipfile
from datetime import date, timedelta

from django.contrib.auth.models import User
from django.core.files.uploadedfile import SimpleUploadedFile
from django.core.management import call_command
from django.test import TestCase, override_settings
from django.utils import timezone
from rest_framework.test import APIClient

from clients.models import ClientProfile
from laboratoires.models import Laboratoire
from workflow.models import JournalOperation

from . import services
from .management.commands.setup_labo_referentiels import PARAMETRES
from .models import DomaineAnalyse, LimiteApplicable, Matrice, MethodeAnalyse, Norme, ParametreAnalytique, UniteMesure, VersionMethode

API = "/api/labo/referentiels/"
MEDIA = tempfile.mkdtemp()


def staff(username, role):
    u = User.objects.create_user(username, f"{username}@test.ci", "x", first_name=username.capitalize())
    ClientProfile.objects.create(user=u, role=role)
    return u


def xlsx(formule="=AVERAGE(B2:B4)", feuille="pH"):
    from openpyxl import Workbook

    wb = Workbook()
    ws = wb.active
    ws.title = feuille
    ws["A1"], ws["B1"] = "Mesure", "Valeur"
    for i, v in enumerate((12.4, 12.6, 12.5), start=2):
        ws[f"A{i}"], ws[f"B{i}"] = f"Mesure {i - 1}", v
    ws["A5"], ws["B5"] = "Moyenne", formule
    ws["B6"] = "=ROUND(B5,1)"
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def docx(paragraphes=("Fiche de pesée", "Opérateur : ........", "Date : [date]"), tableau=(("Echantillon", "Masse"), ("", ""))):
    p = "".join(f"<w:p><w:r><w:t>{t}</w:t></w:r></w:p>" for t in paragraphes)
    rows = "".join("<w:tr>" + "".join(f"<w:tc><w:p><w:r><w:t>{c}</w:t></w:r></w:p></w:tc>" for c in r) + "</w:tr>" for r in tableau)
    xml = f'<?xml version="1.0"?><w:document xmlns:w="x"><w:body>{p}<w:tbl>{rows}</w:tbl></w:body></w:document>'
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("word/document.xml", xml)
    return buf.getvalue()


@override_settings(MEDIA_ROOT=MEDIA)
class Base(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.rea = staff("redacteur", "GESTIONNAIRE")
        cls.resp = staff("responsable", "GESTIONNAIRE")
        cls.tech = staff("technicien", "TECHNICIEN")
        cls.client_labo = staff("client", "CLIENT")
        cls.admin = staff("admin", "ADMIN")
        call_command("setup_labo_referentiels", verbosity=0)
        cls.labo = Laboratoire.objects.get_or_create(code="LEE", defaults={"nom": "Laboratoire des eaux et environnement", "direction": "DEA", "sous_direction": "SDCPPI"})[0]
        cls.chimie = DomaineAnalyse.objects.get(code="CHIM")
        cls.ph = ParametreAnalytique.objects.get(code="PH")
        cls.turb = ParametreAnalytique.objects.get(code="TURBIDITE")
        cls.eaux = Matrice.objects.get(code="EAUX_PROPRES")
        cls.norme = Norme.objects.create(reference="NORME-TEST-1", intitule="Norme d'essai")

    @classmethod
    def tearDownClass(cls):
        super().tearDownClass()
        shutil.rmtree(MEDIA, ignore_errors=True)

    def setUp(self):
        self.c = APIClient()

    def as_(self, u):
        self.c.force_authenticate(u)
        return self.c

    def methode(self, user=None, code="M-PH-01"):
        r = self.as_(user or self.rea).post(API + "methodes/", {"code": code, "intitule": "Détermination du pH", "domaine": self.chimie.pk, "laboratoires": [self.labo.pk], "accreditee": True,
                                                              "principe": "Mesure potentiométrique"}, format="json")
        self.assertEqual(r.status_code, 201, r.data)
        return MethodeAnalyse.objects.get(pk=r.data["id"])

    def complete(self, v, user=None):
        c = self.as_(user or self.rea)
        self.assertEqual(c.post(API + "etapes/", {"version": v.pk, "ordre": 1, "libelle": "Étalonner le pH-mètre", "point_critique": True}, format="json").status_code, 201)
        self.assertEqual(c.post(API + "parametres-methode/", {"version": v.pk, "parametre": self.ph.pk, "plage_min": "0", "plage_max": "14"}, format="json").status_code, 201)

    def version_validee(self, code="M-PH-01", effet=None):
        m = self.methode(code=code)
        v = m.versions.get()
        self.complete(v)
        self.as_(self.rea).post(f"{API}versions-methodes/{v.pk}/soumettre/")
        r = self.as_(self.resp).post(f"{API}versions-methodes/{v.pk}/valider/", {"date_effet": effet} if effet else {}, format="json")
        self.assertEqual(r.status_code, 200, r.data)
        return m, VersionMethode.objects.get(pk=v.pk)


class SocleEtDroitsTests(Base):
    def test_catalogue_de_depart_relancable_et_sans_valeur_scientifique(self):
        self.assertEqual(DomaineAnalyse.objects.count(), 4)
        self.assertEqual(ParametreAnalytique.objects.count(), len(PARAMETRES))
        self.assertGreaterEqual(UniteMesure.objects.count(), 10)
        n = ParametreAnalytique.objects.count()
        ph = ParametreAnalytique.objects.get(code="PH")
        ph.libelle = "pH (modifié par le laboratoire)"
        ph.save()
        call_command("setup_labo_referentiels", verbosity=0)
        self.assertEqual(ParametreAnalytique.objects.count(), n)
        self.assertEqual(ParametreAnalytique.objects.get(code="PH").libelle, "pH (modifié par le laboratoire)")  # n'écrase rien
        self.assertEqual((MethodeAnalyse.objects.count(), LimiteApplicable.objects.count()), (0, 0))  # aucune méthode ni limite préchargée
        self.assertEqual(Norme.objects.filter(reference__startswith="ISO").count(), 0)

    def test_droits_par_role(self):
        self.assertEqual(self.as_(self.tech).get(API + "parametres/").status_code, 200)
        self.assertEqual(self.as_(self.tech).post(API + "domaines/", {"code": "X", "libelle": "X"}, format="json").status_code, 403)
        self.assertEqual(self.as_(self.client_labo).get(API + "parametres/").status_code, 403)
        self.assertEqual(APIClient().get(API + "parametres/").status_code, 401)
        self.assertEqual(self.as_(self.rea).post(API + "domaines/", {"code": "ENV", "libelle": "Environnement"}, format="json").status_code, 201)
        r = self.as_(self.tech).get(API + "references/").data
        self.assertEqual(r["droits"], {"gerer": False, "valider": False})
        self.assertEqual(self.as_(self.resp).get(API + "references/").data["droits"], {"gerer": True, "valider": True})
        self.assertEqual(self.as_(self.admin).get(API + "references/").data["droits"], {"gerer": True, "valider": True})

    def test_crud_unicite_et_utilisation(self):
        c = self.as_(self.rea)
        self.assertEqual(c.post(API + "parametres/", {"code": "PH", "libelle": "Doublon", "domaine": self.chimie.pk}, format="json").status_code, 400)
        self.assertEqual(c.get(API + "parametres/", {"q": "coliformes"}).data[0]["domaine_libelle"], "Analyses microbiologiques")
        r = c.get(API + "parametres/", {"domaine": self.chimie.pk})
        self.assertTrue(all(p["domaine"] == self.chimie.pk for p in r.data))
        self.assertEqual(c.delete(f"{API}domaines/{self.chimie.pk}/").status_code, 400)  # utilisé par des paramètres : à désactiver
        self.assertEqual(c.patch(f"{API}parametres/{self.ph.pk}/", {"decimales": 1}, format="json").status_code, 200)

    def test_types_echantillon_geres_et_proposes_aux_matrices(self):
        self.assertEqual(self.as_(self.tech).post(API + "types-echantillon/", {"nom": "Eau"}, format="json").status_code, 403)
        r = self.as_(self.rea).post(API + "types-echantillon/", {"nom": "Eau", "description": "Eaux de toute nature"}, format="json")
        self.assertEqual(r.status_code, 201, r.data)
        self.assertIn({"id": r.data["id"], "nom": "Eau"}, self.as_(self.tech).get(API + "references/").data["types_echantillon"])
        m = self.as_(self.rea).post(API + "matrices/", {"code": "EAU-MIN", "libelle": "Eau minérale", "type_echantillon": r.data["id"]}, format="json")
        self.assertEqual(m.status_code, 201, m.data)
        self.assertEqual(m.data["type_echantillon_nom"], "Eau")
        self.assertEqual(self.as_(self.rea).get(API + "types-echantillon/", {"q": "eau"}).data[0]["nb_matrices"], 1)
        self.as_(self.rea).patch(f"{API}types-echantillon/{r.data['id']}/", {"actif": False}, format="json")
        self.assertEqual(self.as_(self.rea).get(API + "references/").data["types_echantillon"], [])

    def test_normes_remplacement(self):
        c = self.as_(self.rea)
        nouvelle = Norme.objects.create(reference="NORME-TEST-2", intitule="Nouvelle version")
        r = c.patch(f"{API}normes/{self.norme.pk}/", {"remplacee_par": nouvelle.pk}, format="json")
        self.assertEqual((r.status_code, r.data["statut"], r.data["remplacee_par_reference"]), (200, "REMPLACEE", "NORME-TEST-2"))
        self.assertEqual(c.patch(f"{API}normes/{nouvelle.pk}/", {"remplacee_par": nouvelle.pk}, format="json").status_code, 400)

    def test_operations_journalisees(self):
        self.as_(self.rea).post(API + "domaines/", {"code": "ENV", "libelle": "Environnement"}, format="json")
        j = JournalOperation.objects.filter(modele="labo_referentiels.DomaineAnalyse", action="CREATE").first()
        self.assertEqual(j.acteur, self.rea)


class MethodesTests(Base):
    def test_cycle_de_vie_et_separation_des_taches(self):
        m = self.methode()
        v = m.versions.get()
        self.assertEqual((v.numero, v.statut, v.redigee_par), (1, "BROUILLON", self.rea))
        url = f"{API}versions-methodes/{v.pk}/"
        c = self.as_(self.rea)
        self.assertEqual(c.post(url + "soumettre/").status_code, 400)  # ni paramètre ni étape
        self.complete(v)
        self.assertEqual(c.post(url + "soumettre/").status_code, 200)
        self.assertEqual(c.post(url + "valider/").status_code, 400)  # le rédacteur ne valide pas sa propre méthode
        self.assertEqual(self.as_(self.tech).post(url + "valider/").status_code, 403)
        self.assertEqual(self.as_(self.resp).post(url + "rejeter/", {}, format="json").status_code, 400)  # motif obligatoire
        r = self.as_(self.resp).post(url + "rejeter/", {"motif": "Préciser les points critiques"}, format="json")
        self.assertEqual((r.data["statut"], r.data["motif_rejet"]), ("BROUILLON", "Préciser les points critiques"))
        c.post(url + "soumettre/")
        r = self.as_(self.resp).post(url + "valider/")
        self.assertEqual((r.status_code, r.data["statut"], r.data["date_effet"]), (200, "VALIDEE", timezone.localdate().isoformat()))
        self.assertEqual(r.data["validee_par_nom"], "Responsable")

    def test_notifications_du_circuit_de_validation(self):
        from notifications.models import Notification

        sd = staff("sousdirecteur", "SOUS_DIRECTEUR")
        m = self.methode()
        v = m.versions.get()
        self.complete(v)
        url = f"{API}versions-methodes/{v.pk}/"
        self.as_(self.rea).post(url + "soumettre/")
        a_valider = Notification.objects.filter(titre="Méthode à valider : M-PH-01 v1")
        destinataires = set(a_valider.values_list("user__username", flat=True))
        self.assertTrue({"responsable", "admin"} <= destinataires, destinataires)
        self.assertNotIn("redacteur", destinataires)  # l'auteur ne valide pas sa propre méthode
        self.assertNotIn("technicien", destinataires)
        from clients.permissions_catalog import user_has_permission

        self.assertEqual("sousdirecteur" in destinataires, user_has_permission(sd, "referentiels.valider"))
        self.as_(self.resp).post(url + "rejeter/", {"motif": "Préciser l'écart toléré"}, format="json")
        self.assertTrue(Notification.objects.filter(user=self.rea, titre="Méthode à corriger : M-PH-01 v1", message="Préciser l'écart toléré").exists())
        self.as_(self.rea).post(url + "soumettre/")
        self.as_(self.resp).post(url + "valider/")
        self.assertTrue(Notification.objects.filter(user=self.rea, titre="Méthode validée : M-PH-01 v1").exists())
        r = self.as_(self.rea).post(API + "limites/", {"parametre": self.ph.pk, "matrice": self.eaux.pk, "reference_texte": "Texte X", "type_limite": "PLAGE", "valeur_min": "1", "valeur_max": "2",
                                                       "date_effet": "2026-01-01"}, format="json")
        self.assertTrue(Notification.objects.filter(user=self.resp, titre="Limite à valider : pH").exists())
        self.assertFalse(Notification.objects.filter(user=self.rea, titre="Limite à valider : pH").exists())
        self.as_(self.resp).post(f"{API}limites/{r.data['id']}/valider/")
        self.assertTrue(Notification.objects.filter(user=self.rea, titre="Limite validée : pH").exists())

    def test_le_sous_directeur_valide_sans_droit_de_rediger(self):
        from clients.permissions_catalog import user_has_permission

        sd = staff("sd", "SOUS_DIRECTEUR")
        self.assertEqual((user_has_permission(sd, "referentiels.manage"), user_has_permission(sd, "referentiels.valider")), (False, True))
        m = self.methode()
        v = m.versions.get()
        self.complete(v)
        url = f"{API}versions-methodes/{v.pk}/"
        self.as_(self.rea).post(url + "soumettre/")
        self.assertEqual(self.as_(sd).post(url + "soumettre/").status_code, 403)  # il ne rédige pas
        self.assertEqual(self.as_(sd).post(url + "rejeter/", {"motif": "À revoir"}, format="json").status_code, 200)
        self.as_(self.rea).post(url + "soumettre/")
        r = self.as_(sd).post(url + "valider/")
        self.assertEqual((r.status_code, r.data["statut"]), (200, "VALIDEE"))
        self.assertEqual(self.as_(self.tech).post(url + "valider/").status_code, 403)
        l = self.as_(self.rea).post(API + "limites/", {"parametre": self.ph.pk, "matrice": self.eaux.pk, "reference_texte": "Texte X", "type_limite": "PLAGE", "valeur_min": "1", "valeur_max": "2",
                                                       "date_effet": "2026-01-01"}, format="json").data["id"]
        self.assertEqual(self.as_(sd).post(f"{API}limites/{l}/valider/").status_code, 200)
        self.assertEqual(self.as_(sd).post(f"{API}limites/{l}/abroger/", {}, format="json").status_code, 200)
        self.assertEqual(self.as_(sd).patch(f"{API}methodes/{m.pk}/", {"accreditee": False}, format="json").status_code, 403)

    def test_version_validee_non_modifiable(self):
        m, v = self.version_validee()
        c = self.as_(self.rea)
        self.assertEqual(c.patch(f"{API}versions-methodes/{v.pk}/", {"principe": "Autre"}, format="json").status_code, 400)
        self.assertEqual(c.post(API + "etapes/", {"version": v.pk, "ordre": 2, "libelle": "Rinçage"}, format="json").status_code, 400)
        self.assertEqual(c.post(API + "parametres-methode/", {"version": v.pk, "parametre": self.turb.pk}, format="json").status_code, 400)
        self.assertEqual(c.delete(f"{API}etapes/{v.etapes.first().pk}/").status_code, 400)

    def test_nouvelle_version_copie_et_remplace(self):
        m, v1 = self.version_validee(effet="2026-01-01")
        c = self.as_(self.rea)
        r = c.post(f"{API}methodes/{m.pk}/nouvelle-version/", {"motif": "Révision annuelle"}, format="json")
        self.assertEqual((r.status_code, r.data["numero"], r.data["statut"]), (201, 2, "BROUILLON"))
        v2 = VersionMethode.objects.get(pk=r.data["id"])
        self.assertEqual((v2.etapes.count(), v2.parametres.count(), v2.principe), (1, 1, "Mesure potentiométrique"))
        self.assertEqual(c.post(f"{API}methodes/{m.pk}/nouvelle-version/", {}, format="json").status_code, 400)  # un brouillon existe déjà
        c.post(f"{API}versions-methodes/{v2.pk}/soumettre/")
        self.assertEqual(self.as_(self.resp).post(f"{API}versions-methodes/{v2.pk}/valider/", {"date_effet": "2026-06-01"}, format="json").status_code, 200)
        v1.refresh_from_db()
        self.assertEqual((v1.statut, v1.date_fin), ("OBSOLETE", date(2026, 5, 31)))
        for jour, attendu in (("2025-12-31", []), ("2026-03-01", [1]), ("2026-05-31", [1]), ("2026-06-01", [2]), ("2027-01-01", [2])):
            r = c.get(API + "methodes/en-vigueur/", {"date": jour})
            self.assertEqual([x["version"] for x in r.data], attendu, jour)
        self.assertEqual(c.get(API + "methodes/en-vigueur/", {"date": "pas-une-date"}).status_code, 400)

    def test_controles_des_parametres_de_methode(self):
        v = self.methode().versions.get()
        c = self.as_(self.rea)
        corps = {"version": v.pk, "parametre": self.ph.pk}
        self.assertEqual(c.post(API + "parametres-methode/", {**corps, "plage_min": "14", "plage_max": "0"}, format="json").status_code, 400)
        self.assertEqual(c.post(API + "parametres-methode/", {**corps, "limite_detection": "0.5", "limite_quantification": "0.1"}, format="json").status_code, 400)
        self.assertEqual(c.post(API + "parametres-methode/", corps, format="json").status_code, 201)
        self.assertEqual(c.post(API + "parametres-methode/", corps, format="json").status_code, 400)  # paramètre déjà couvert par cette version

    def test_methode_visible_avec_ses_versions(self):
        m, _ = self.version_validee()
        d = self.as_(self.tech).get(f"{API}methodes/{m.pk}/").data
        self.assertEqual((d["code"], d["en_vigueur"]["numero"], len(d["versions_resume"])), ("M-PH-01", 1, 1))
        self.assertEqual(d["laboratoires_noms"], [self.labo.nom])
        self.assertEqual(self.as_(self.rea).post(API + "methodes/", {"code": "M-PH-01", "intitule": "Doublon", "domaine": self.chimie.pk}, format="json").status_code, 400)


class LimitesTests(Base):
    def limite(self, **kw):
        corps = {"parametre": self.turb.pk, "matrice": self.eaux.pk, "norme": self.norme.pk, "type_limite": "MAX", "valeur_max": "5", "date_effet": "2026-01-01", **kw}
        return self.as_(self.rea).post(API + "limites/", corps, format="json")

    def test_controles_de_saisie(self):
        self.assertEqual(self.limite().status_code, 201)
        self.assertEqual(self.limite(valeur_max=None).status_code, 400)  # maximum requis
        self.assertEqual(self.limite(type_limite="PLAGE", valeur_min="6.5").status_code, 400)  # plage incomplète
        self.assertEqual(self.limite(type_limite="PLAGE", valeur_min="9", valeur_max="6").status_code, 400)
        self.assertEqual(self.limite(type_limite="ABSENCE", valeur_max=None).status_code, 400)  # mention requise
        self.assertEqual(self.limite(type_limite="ABSENCE", valeur_max=None, mention="absence dans 25 g").status_code, 201)
        self.assertEqual(self.limite(norme=None).status_code, 400)  # une limite cite sa source
        self.assertEqual(self.limite(norme=None, reference_texte="Cahier des charges client").status_code, 201)
        self.assertEqual(self.limite(date_fin="2025-12-31").status_code, 400)

    def test_validation_chevauchement_et_abrogation(self):
        l1 = LimiteApplicable.objects.get(pk=self.limite().data["id"])
        url = f"{API}limites/{l1.pk}/"
        self.assertEqual(self.as_(self.rea).post(url + "valider/").status_code, 400)  # même personne
        self.assertEqual(self.as_(self.tech).post(url + "valider/").status_code, 403)
        self.assertEqual(self.as_(self.resp).post(url + "valider/").status_code, 200)
        l2 = self.limite(valeur_max="3", date_effet="2026-06-01").data["id"]
        r = self.as_(self.resp).post(f"{API}limites/{l2}/valider/")
        self.assertEqual(r.status_code, 400)  # chevauche la limite en vigueur, sans fin
        self.assertIn("chevauche", str(r.data))
        self.assertEqual(self.as_(self.resp).post(url + "abroger/", {"date_fin": "2026-05-31"}, format="json").data["statut"], "ABROGEE")
        self.assertEqual(self.as_(self.resp).post(f"{API}limites/{l2}/valider/").status_code, 200)
        self.assertEqual(self.as_(self.rea).patch(url, {"valeur_max": "9"}, format="json").status_code, 400)  # une limite validée ne se modifie plus
        self.assertEqual(self.as_(self.rea).delete(url).status_code, 400)

    def test_limite_applicable_a_une_date_et_une_matrice(self):
        general = LimiteApplicable.objects.get(pk=self.limite(matrice=None, valeur_max="10").data["id"])
        precise = LimiteApplicable.objects.get(pk=self.limite(valeur_max="5").data["id"])
        for l in (general, precise):
            self.as_(self.resp).post(f"{API}limites/{l.pk}/valider/")
        c = self.as_(self.tech)
        r = c.get(API + "limites/applicables/", {"parametre": self.turb.pk, "matrice": self.eaux.pk, "date": "2026-03-01"})
        self.assertEqual([x["valeur_max"] for x in r.data], ["5.000000", "10.000000"])  # la plus précise (matrice) passe en premier
        r = c.get(API + "limites/applicables/", {"parametre": self.turb.pk, "date": "2026-03-01"})
        self.assertEqual([x["valeur_max"] for x in r.data], ["10.000000"])  # sans matrice : limite générale seulement
        self.assertEqual(c.get(API + "limites/applicables/", {"parametre": self.turb.pk, "matrice": self.eaux.pk, "date": "2025-12-31"}).data, [])  # avant la date d'effet
        self.assertEqual(c.get(API + "limites/applicables/", {"parametre": 999999}).status_code, 404)
        brouillon = self.limite(valeur_max="1").data["id"]
        self.assertEqual(LimiteApplicable.objects.get(pk=brouillon).statut, "BROUILLON")
        self.assertEqual(len(c.get(API + "limites/applicables/", {"parametre": self.turb.pk, "matrice": self.eaux.pk, "date": "2026-03-01"}).data), 2)  # un brouillon n'est jamais applicable


class ModelesEtImportsTests(Base):
    def importer(self, nom, contenu, user=None):
        return self.as_(user or self.rea).post(API + "imports/", {"fichier": SimpleUploadedFile(nom, contenu)}, format="multipart")

    def test_analyse_d_un_classeur_excel(self):
        contenu = xlsx()  # mêmes octets pour le doublon (openpyxl horodate chaque classeur généré)
        r = self.importer("fiche_ph.xlsx", contenu)
        self.assertEqual(r.status_code, 201, r.data)
        a = r.data["analyse"]
        self.assertEqual((a["type"], a["nb_feuilles"], a["nb_formules"], a["fonctions"]), ("EXCEL", 1, 2, ["AVERAGE", "ROUND"]))
        f = a["feuilles"][0]["formules"]
        self.assertEqual((f[0]["cellule"], f[0]["formule"], f[0]["libelle"]), ("B5", "=AVERAGE(B2:B4)", "Moyenne"))  # libellé repris de la cellule voisine
        self.assertEqual(self.importer("fiche_ph.xlsx", contenu).status_code, 400)  # déjà importé
        self.assertEqual(self.importer("autre.xlsx", xlsx("=SUM(B2:B4)", "Dosage")).status_code, 201)

    def test_analyse_d_un_document_word(self):
        r = self.importer("fiche_pesee.docx", docx())
        self.assertEqual(r.status_code, 201, r.data)
        a = r.data["analyse"]
        self.assertEqual((a["type"], a["nb_tableaux"], a["tableaux"][0]["entete"]), ("WORD", 1, ["Echantillon", "Masse"]))
        self.assertEqual(a["apercu"][0], "Fiche de pesée")
        self.assertGreaterEqual(a["nb_champs_a_remplir"], 2)  # « ........ » et « [date] »

    def test_fichiers_refuses(self):
        self.assertEqual(self.importer("ancien.xls", b"x").status_code, 400)
        self.assertEqual(self.importer("ancien.doc", b"x").status_code, 400)
        self.assertEqual(self.importer("notes.txt", b"bonjour").status_code, 400)
        self.assertEqual(self.importer("faux.xlsx", b"ceci n'est pas un zip").status_code, 400)
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
            z.writestr("xl/workbook.xml", b"0" * (130 * 1024 * 1024))  # fichier piégé : petit une fois compressé, énorme décompressé
        self.assertLess(len(buf.getvalue()), 10 * 1024 * 1024)
        r = self.importer("piege.xlsx", buf.getvalue())
        self.assertEqual(r.status_code, 400)
        self.assertIn("décompressé", str(r.data))
        self.assertEqual(self.as_(self.client_labo).post(API + "imports/", {"fichier": SimpleUploadedFile("a.xlsx", xlsx())}, format="multipart").status_code, 403)

    def test_formule_jamais_executee(self):
        r = self.importer("danger.xlsx", xlsx('=HYPERLINK("http://exemple.test","x")'))
        self.assertEqual(r.status_code, 201)
        self.assertEqual(r.data["analyse"]["feuilles"][0]["formules"][0]["formule"], '=HYPERLINK("http://exemple.test","x")')  # conservée comme texte

    def test_rattachement_a_un_modele_et_versions(self):
        imp = self.importer("fiche_ph.xlsx", xlsx()).data["id"]
        c = self.as_(self.rea)
        self.assertEqual(c.post(f"{API}imports/{imp}/rattacher/", {}, format="json").status_code, 400)  # ni modèle ni code
        r = c.post(f"{API}imports/{imp}/rattacher/", {"code": "FICHE-PH", "titre": "Fiche de détermination du pH", "categorie": "PH"}, format="json")
        self.assertEqual((r.status_code, r.data["statut"], r.data["modele_code"]), (200, "RATTACHE", "FICHE-PH"))
        self.assertEqual(c.post(f"{API}imports/{imp}/rattacher/", {"code": "AUTRE", "titre": "x"}, format="json").status_code, 400)  # déjà traité
        m = c.get(API + "modeles/").data[0]
        self.assertEqual((m["code"], m["type_libelle"], m["versions"][0]["numero"], m["versions"][0]["statut"]), ("FICHE-PH", "Excel", 1, "BROUILLON"))
        vid = m["versions"][0]["id"]
        self.assertEqual(c.post(f"{API}versions-modeles/{vid}/valider/").status_code, 400)  # celui qui a déposé ne valide pas
        self.assertEqual(self.as_(self.tech).post(f"{API}versions-modeles/{vid}/valider/").status_code, 403)
        self.assertEqual(self.as_(self.resp).post(f"{API}versions-modeles/{vid}/valider/").data["statut"], "VALIDE")
        r = self.as_(self.resp).get(f"{API}versions-modeles/{vid}/telecharger/")
        self.assertEqual((r.status_code, b"".join(r.streaming_content)[:2]), (200, b"PK"))

    def test_nouvelles_versions_d_un_modele(self):
        mid = self.as_(self.rea).post(API + "modeles/", {"code": "FICHE-PESEE", "titre": "Fiche de pesée", "type_document": "WORD", "categorie": "PESEE", "laboratoire": self.labo.pk}, format="json").data["id"]
        url = f"{API}modeles/{mid}/versions/"
        c = self.as_(self.rea)
        self.assertEqual(c.post(url, {"fichier": SimpleUploadedFile("p.xlsx", xlsx())}, format="multipart").status_code, 400)  # modèle Word : fichier Word
        r = c.post(url, {"fichier": SimpleUploadedFile("pesee.docx", docx()), "commentaire": "Version initiale"}, format="multipart")
        self.assertEqual((r.status_code, r.data["numero"]), (201, 1))
        self.assertEqual(c.post(url, {"fichier": SimpleUploadedFile("pesee.docx", docx())}, format="multipart").status_code, 400)  # identique
        self.assertEqual(c.post(url, {"fichier": SimpleUploadedFile("pesee2.docx", docx(("Fiche de pesée v2",)))}, format="multipart").status_code, 400)  # un brouillon existe déjà
        self.as_(self.resp).post(f"{API}versions-modeles/{r.data['id']}/valider/")
        r2 = self.as_(self.rea).post(url, {"fichier": SimpleUploadedFile("pesee2.docx", docx(("Fiche de pesée v2",)))}, format="multipart")
        self.assertEqual((r2.status_code, r2.data["numero"]), (201, 2))
        self.as_(self.resp).post(f"{API}versions-modeles/{r2.data['id']}/valider/")
        statuts = {v["numero"]: v["statut"] for v in self.as_(self.tech).get(f"{API}modeles/{mid}/").data["versions"]}
        self.assertEqual(statuts, {1: "OBSOLETE", 2: "VALIDE"})  # une seule version valide à la fois
        self.assertEqual(self.as_(self.rea).delete(f"{API}versions-modeles/{r.data['id']}/").status_code, 400)  # une version validée ou obsolète se conserve

    def test_import_rejete(self):
        imp = self.importer("vieux.xlsx", xlsx()).data["id"]
        r = self.as_(self.rea).post(f"{API}imports/{imp}/rejeter/", {"motif": "Doublon de la fiche validée"}, format="json")
        self.assertEqual((r.data["statut"], r.data["note"]), ("REJETE", "Doublon de la fiche validée"))
        self.assertEqual(self.importer("vieux.xlsx", xlsx()).status_code, 201)  # un import rejeté peut être refait


class UtilitairesTests(TestCase):
    def test_periode_de_validite_d_une_limite(self):
        # Le service ne dépend pas de l'API : une limite abrogée cesse d'être applicable après sa date de fin.
        call_command("setup_labo_referentiels", verbosity=0)
        p = ParametreAnalytique.objects.get(code="PH")
        n = Norme.objects.create(reference="N-1", intitule="N")
        u = User.objects.create_user("u", password="x")
        l = LimiteApplicable.objects.create(parametre=p, norme=n, type_limite="MAX", valeur_max=8, date_effet=date(2026, 1, 1), statut="VALIDEE", saisi_par=u)
        self.assertEqual(len(services.limites_applicables(p, None, date(2026, 6, 1))), 1)
        services.abroger_limite(l, u, date(2026, 6, 30))
        self.assertEqual(len(services.limites_applicables(p, None, date(2026, 6, 30))), 1)  # abrogée : applicable jusqu'à sa date de fin (relecture d'analyses anciennes)
        self.assertEqual(len(services.limites_applicables(p, None, date(2026, 7, 1))), 0)
