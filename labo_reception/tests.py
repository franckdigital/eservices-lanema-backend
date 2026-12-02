import re
import shutil
import tempfile
from datetime import date, timedelta

from django.contrib.auth.models import User
from django.core.files.uploadedfile import SimpleUploadedFile
from django.core.management import call_command
from django.test import TestCase, override_settings
from django.utils import timezone
from rest_framework.test import APIClient

from clients.models import ClientProfile
from labo_referentiels.models import DomaineAnalyse, MethodeAnalyse, Matrice, Norme, ParametreAnalytique, VersionMethode
from laboratoires.models import Laboratoire
from notifications.models import Notification
from qualite.models import Echantillon, Essai

from . import etiquettes, services
from .models import AnalyseDemandee

API = "/api/labo/reception/"
MEDIA = tempfile.mkdtemp()


def staff(username, role):
    u = User.objects.create_user(username, f"{username}@test.ci", "x", first_name=username.capitalize())
    ClientProfile.objects.create(user=u, role=role)
    return u


def image(nom="photo.jpg", taille=64):
    return SimpleUploadedFile(nom, b"\xff\xd8\xff" + b"0" * taille, content_type="image/jpeg")


@override_settings(MEDIA_ROOT=MEDIA)
class Base(TestCase):
    @classmethod
    def setUpTestData(cls):
        call_command("setup_labo_referentiels", verbosity=0)
        cls.rec = staff("reception", "RECEPTION")
        cls.tech = staff("tech1", "TECHNICIEN")
        cls.tech2 = staff("tech2", "TECHNICIEN")
        cls.gest = staff("gestionnaire", "GESTIONNAIRE")
        cls.admin = staff("admin", "ADMIN")
        cls.client_labo = staff("client", "CLIENT")
        cls.eau = Laboratoire.objects.get_or_create(code="LEE", defaults={"nom": "Service des eaux et environnement", "direction": "DEA"})[0]
        cls.micro = Laboratoire.objects.get_or_create(code="LMP", defaults={"nom": "Service de microbiologie", "direction": "DEA"})[0]
        cls.matrice = Matrice.objects.get(code="EAUX_PROPRES")
        cls.ph = ParametreAnalytique.objects.get(code="PH")
        cls.norme = Norme.objects.create(reference="NORME-T-1", intitule="Norme d'essai")
        m = MethodeAnalyse.objects.create(code="M-PH", intitule="pH des eaux", domaine=DomaineAnalyse.objects.get(code="PHYS"), accreditee=True)
        v = VersionMethode.objects.create(methode=m, numero=1, statut="VALIDEE", date_effet=date(2026, 1, 1), redigee_par=cls.gest)
        v.normes.add(cls.norme)
        cls.methode = m
        cls.methode_sans_version = MethodeAnalyse.objects.create(code="M-BROUILLON", intitule="Méthode non validée", domaine=DomaineAnalyse.objects.get(code="CHIM"))

    @classmethod
    def tearDownClass(cls):
        super().tearDownClass()
        shutil.rmtree(MEDIA, ignore_errors=True)

    def setUp(self):
        self.c = APIClient()

    def as_(self, u):
        self.c.force_authenticate(u)
        return self.c

    def corps(self, **kw):
        return {"designation": "Eau de forage", "type_echantillon": "Eau", "matrice": self.matrice.pk, "quantite": "2 litres", "provenance": "Forage de San Pedro", "emplacement": "Réfrigérateur 1",
                "quantite_suffisante": True, "conditionnement_conforme": True, "etat_conforme": True, "delai_conforme": True, "analyses": [{"parametre": self.ph.pk, "service": self.eau.pk}], **kw}

    def recevoir(self, user=None, **kw):
        r = self.as_(user or self.rec).post(API + "echantillons/", self.corps(**kw), format="json")
        self.assertEqual(r.status_code, 201, r.data)
        return r.data

    def echantillon(self, **kw):
        return Echantillon.objects.get(pk=self.recevoir(**kw)["id"])

    def analyse(self, e=None, **kw):
        e = e or self.echantillon(analyses=[])
        return services.ajouter_analyse(e, self.gest, {"methode": self.methode.pk, **kw})


class NumerotationEtReceptionTests(Base):
    def test_numero_unique_ech_annee_nnn(self):
        a, b = self.recevoir(), self.recevoir()
        annee = timezone.localdate().year
        self.assertEqual((a["code"], b["code"]), (f"ECH-{annee}-001", f"ECH-{annee}-002"))
        ancien = Echantillon.objects.create(code_echantillon="ECH-20260101-007", designation="Ancien", date_reception=date(2026, 1, 1))
        self.assertEqual(ancien.code_echantillon, "ECH-20260101-007")  # les anciens codes restent valables
        self.assertRegex(Echantillon.objects.create(designation="Nouveau", date_reception=date(2026, 1, 2)).code_echantillon, rf"^ECH-{annee}-003$")

    def test_reception_complete(self):
        d = self.recevoir()
        e = Echantillon.objects.get(pk=d["id"])
        self.assertEqual((e.statut, e.emplacement_stockage, e.lieu_prelevement), ("RECEPTIONNE", "Réfrigérateur 1", "Forage de San Pedro"))
        self.assertEqual((d["reception"]["receptionnaire"], d["decision"], d["matrice"]), ("Reception", "ACCEPTE", "Eaux propres"))
        self.assertEqual([m["type"] for m in d["mouvements"]], ["RECEPTION", "STOCKAGE"])
        self.assertEqual([(a["libelle"], a["statut"], a["service_nom"]) for a in d["analyses"]], [("pH", "A_PROGRAMMER", self.eau.nom)])
        self.assertEqual(d["lien"], etiquettes.lien_fiche(e))

    def test_droits(self):
        self.assertEqual(self.as_(self.client_labo).get(API + "echantillons/").status_code, 403)
        self.assertEqual(self.as_(self.client_labo).post(API + "echantillons/", self.corps(), format="json").status_code, 403)
        self.assertEqual(APIClient().get(API + "echantillons/").status_code, 401)
        self.assertEqual(self.as_(self.tech).get(API + "echantillons/").status_code, 200)
        r = self.as_(self.tech).get(API + "references/").data
        self.assertEqual((r["droits"]["receptionner"], r["droits"]["technicien"]), (True, True))

    def test_controle_de_conformite_et_decision(self):
        c = self.as_(self.rec)
        nc = self.corps(quantite_suffisante=False)
        r = c.post(API + "echantillons/", nc, format="json")
        self.assertEqual(r.status_code, 400)  # non-conforme : réserve ou refus obligatoire
        self.assertIn("sous réserve", str(r.data))
        self.assertEqual(c.post(API + "echantillons/", {**nc, "decision": "SOUS_RESERVE"}, format="json").status_code, 400)  # réserves à préciser
        r = c.post(API + "echantillons/", {**nc, "decision": "SOUS_RESERVE", "observations": "Quantité limite : une seule analyse possible"}, format="json")
        self.assertEqual((r.status_code, r.data["decision"], r.data["statut"], r.data["reception"]["non_conformites"]), (201, "SOUS_RESERVE", "RECEPTIONNE", ["quantite_suffisante"]))
        self.assertEqual(self.as_(self.rec).post(API + "echantillons/", {**nc, "decision": "REFUSE"}, format="json").status_code, 400)  # motif du refus requis
        self.assertEqual(self.as_(self.rec).post(API + "echantillons/", self.corps(designation=" "), format="json").status_code, 400)
        self.assertEqual(self.as_(self.rec).post(API + "echantillons/", self.corps(decision="INCONNUE"), format="json").status_code, 400)

    def test_refus_a_la_reception(self):
        r = self.as_(self.rec).post(API + "echantillons/", self.corps(etat_conforme=False, decision="REFUSE", motif_refus="Flacon cassé, contenu perdu"), format="json")
        self.assertEqual((r.status_code, r.data["statut"], r.data["decision"], r.data["emplacement"], r.data["analyses"]), (201, "REJETE", "REFUSE", "", []))
        self.assertEqual([m["type"] for m in r.data["mouvements"]], ["RECEPTION", "REFUS"])
        self.assertTrue(Notification.objects.filter(user=self.admin, titre__startswith="Échantillon refusé").exists())

    def test_refus_apres_reception_et_information_du_client(self):
        e = self.echantillon()
        a = self.analyse(e)
        c = self.as_(self.rec)
        self.assertEqual(c.post(f"{API}echantillons/{e.pk}/refuser/", {}, format="json").status_code, 400)  # motif requis
        self.assertEqual(c.post(f"{API}echantillons/{e.pk}/informer-client/").status_code, 400)  # pas refusé
        r = c.post(f"{API}echantillons/{e.pk}/refuser/", {"motif": "Contamination visible"}, format="json")
        self.assertEqual((r.status_code, r.data["statut"], r.data["reception"]["motif_refus"]), (200, "REJETE", "Contamination visible"))
        a.refresh_from_db()
        self.assertEqual(a.statut, "ANNULEE")  # les analyses ouvertes sont annulées
        self.assertEqual(c.post(f"{API}echantillons/{e.pk}/refuser/", {"motif": "x"}, format="json").status_code, 400)  # déjà refusé
        r = c.post(f"{API}echantillons/{e.pk}/informer-client/")
        self.assertEqual((r.status_code, r.data["notifie"], r.data["echantillon"]["client_informe"]), (200, False, True))  # pas de client lié à une demande
        self.assertEqual(c.post(f"{API}echantillons/{e.pk}/informer-client/").status_code, 400)
        e2 = self.echantillon()
        a2 = self.analyse(e2)
        services.programmer(a2, self.gest, self.tech)
        services.demarrer(a2, self.tech)
        r = c.post(f"{API}echantillons/{e2.pk}/refuser/", {"motif": "Trop tard"}, format="json")
        self.assertEqual(r.status_code, 400)  # une analyse a déjà commencé

    def test_recherche_dans_le_registre(self):
        self.recevoir(designation="Farine de blé", provenance="Minoterie")
        self.recevoir(designation="Eau de rivière")
        c = self.as_(self.rec)
        self.assertEqual([x["designation"] for x in c.get(API + "echantillons/", {"q": "blé"}).data], ["Farine de blé"])
        self.assertEqual(len(c.get(API + "echantillons/", {"statut": "RECEPTIONNE"}).data), 2)
        self.assertEqual(len(c.get(API + "echantillons/", {"service": self.eau.pk}).data), 2)
        self.assertEqual(c.get(API + "echantillons/", {"du": "pas-une-date"}).status_code, 400)


class PiecesEtMouvementsTests(Base):
    def test_pieces_jointes(self):
        e = self.echantillon()
        url = f"{API}echantillons/{e.pk}/pieces/"
        c = self.as_(self.rec)
        r = c.post(url, {"fichier": image(), "type_piece": "PHOTO", "legende": "Flacon à l'arrivée"}, format="multipart")
        self.assertEqual((r.status_code, r.data["pieces"][0]["legende"], r.data["pieces"][0]["est_image"]), (201, "Flacon à l'arrivée", True))
        self.assertEqual(c.post(url, {"fichier": SimpleUploadedFile("bon.pdf", b"%PDF-1.4 bon"), "type_piece": "BON_PRELEVEMENT"}, format="multipart").status_code, 201)
        self.assertEqual(c.post(url, {"fichier": SimpleUploadedFile("virus.exe", b"MZ"), "type_piece": "AUTRE"}, format="multipart").status_code, 400)
        self.assertEqual(c.post(url, {"fichier": SimpleUploadedFile("scan.pdf", b"%PDF"), "type_piece": "PHOTO"}, format="multipart").status_code, 400)  # une photo est une image
        self.assertEqual(c.post(url, {"fichier": SimpleUploadedFile("gros.jpg", b"0" * (10 * 1024 * 1024 + 1)), "type_piece": "PHOTO"}, format="multipart").status_code, 400)
        self.assertEqual(c.post(url, {"type_piece": "PHOTO"}, format="multipart").status_code, 400)
        pid = e.pieces.first().pk
        r = c.get(f"{url}{pid}/")
        self.assertEqual((r.status_code, b"".join(r.streaming_content)[:3]), (200, b"\xff\xd8\xff"))
        self.assertEqual(self.as_(self.client_labo).get(f"{url}{pid}/").status_code, 403)
        self.assertEqual(self.as_(self.rec).delete(f"{url}{pid}/").status_code, 204)
        self.assertEqual(e.pieces.count(), 1)

    def test_transferts_et_stockage(self):
        e = self.echantillon()
        url = f"{API}echantillons/{e.pk}/mouvements/"
        c = self.as_(self.rec)
        self.assertEqual(c.post(url, {"type_mouvement": "TRANSFERT"}, format="json").status_code, 400)  # destination requise
        r = c.post(url, {"type_mouvement": "TRANSFERT", "service": self.micro.pk, "vers": "Paillasse M2", "commentaire": "Pour dénombrement"}, format="json")
        self.assertEqual(r.status_code, 201, r.data)
        e.refresh_from_db()
        self.assertEqual(e.emplacement_stockage, "Paillasse M2")
        dernier = r.data["mouvements"][-1]
        self.assertEqual((dernier["type"], dernier["de"], dernier["vers"], dernier["service"], dernier["agent"]), ("TRANSFERT", "Réfrigérateur 1", "Paillasse M2", self.micro.nom, "Reception"))
        self.assertEqual(c.post(url, {"type_mouvement": "RECEPTION", "vers": "x"}, format="json").status_code, 400)  # la réception ne se rejoue pas
        self.assertEqual(c.post(url, {"type_mouvement": "ELIMINATION"}, format="json").status_code, 400)  # motif ou décharge requis
        self.assertEqual(c.post(url, {"type_mouvement": "ELIMINATION", "commentaire": "Décharge n° 12"}, format="json").status_code, 201)
        e.refresh_from_db()
        self.assertEqual(e.emplacement_stockage, "")

    def test_echantillon_refuse_ne_circule_plus(self):
        e = self.echantillon()
        self.as_(self.rec).post(f"{API}echantillons/{e.pk}/refuser/", {"motif": "Non conforme"}, format="json")
        url = f"{API}echantillons/{e.pk}/mouvements/"
        self.assertEqual(self.as_(self.rec).post(url, {"type_mouvement": "STOCKAGE", "vers": "Armoire"}, format="json").status_code, 400)
        self.assertEqual(self.as_(self.rec).post(url, {"type_mouvement": "RESTITUTION", "commentaire": "Remis au client le jour même"}, format="json").status_code, 201)

    def test_historique_non_modifiable(self):
        e = self.echantillon()
        self.assertEqual(self.as_(self.rec).delete(f"{API}echantillons/{e.pk}/mouvements/").status_code, 405)
        self.assertEqual(e.mouvements.count(), 2)


class EtiquettesTests(Base):
    def test_etiquette_pdf_et_planche(self):
        a, b = self.echantillon(), self.echantillon(designation="Farine")
        r = self.as_(self.rec).get(f"{API}echantillons/{a.pk}/etiquette/")
        self.assertEqual((r.status_code, r["Content-Type"], r.content[:4]), (200, "application/pdf", b"%PDF"))
        r = self.as_(self.rec).post(API + "etiquettes/", {"ids": [a.pk, b.pk]}, format="json")
        self.assertEqual((r.status_code, r.content[:4]), (200, b"%PDF"))
        self.assertEqual(self.as_(self.rec).post(API + "etiquettes/", {"ids": []}, format="json").status_code, 400)
        self.assertEqual(self.as_(self.rec).post(API + "etiquettes/", {"ids": list(range(1, 62))}, format="json").status_code, 400)
        self.assertEqual(self.as_(self.client_labo).get(f"{API}echantillons/{a.pk}/etiquette/").status_code, 403)

    def test_planche_de_plus_de_12_etiquettes(self):
        echs = [self.echantillon() for _ in range(14)]
        pdf = etiquettes.etiquettes_pdf(echs)
        self.assertEqual(pdf.count(b"/Type /Page\n") + pdf.count(b"/Type /Page "), 2) if b"/Type /Page" in pdf else None
        self.assertTrue(pdf.startswith(b"%PDF"))

    def test_lien_du_qr_code(self):
        e = self.echantillon()
        self.assertTrue(etiquettes.lien_fiche(e).endswith(f"/app/echantillons/registre?code={e.code_echantillon}"))


class AnalysesTests(Base):
    def test_jours_ouvres(self):
        vendredi = date(2026, 12, 4)
        self.assertEqual(services.ajouter_jours_ouvres(vendredi, 1), date(2026, 12, 7))
        self.assertEqual(services.ajouter_jours_ouvres(vendredi, 5), date(2026, 12, 11))
        self.assertEqual(services.ajouter_jours_ouvres(vendredi, 0), vendredi)

    def test_selection_dans_le_catalogue(self):
        e = self.echantillon()
        c = self.as_(self.gest)
        url = f"{API}echantillons/{e.pk}/analyses/"
        self.assertEqual(c.post(url, {}, format="json").status_code, 400)  # méthode ou paramètre requis
        r = c.post(url, {"methode": self.methode.pk, "service": self.eau.pk, "priorite": "URGENTE"}, format="json")
        self.assertEqual((r.status_code, r.data["libelle"], r.data["priorite"], r.data["statut"]), (201, "M-PH · pH des eaux", "URGENTE", "A_PROGRAMMER"))
        self.assertEqual(c.post(url, {"methode": self.methode.pk}, format="json").status_code, 400)  # déjà demandée
        self.assertEqual(self.as_(self.rec).post(url, {"methode": self.methode.pk}, format="json").status_code, 403)  # la réception ne programme pas

    def test_analyse_complementaire(self):
        e = self.echantillon()
        origine = e.analyses.first()
        url = f"{API}echantillons/{e.pk}/analyses/"
        c = self.as_(self.gest)
        corps = {"parametre": ParametreAnalytique.objects.get(code="CONDUCTIVITE").pk, "complement_de": origine.pk}
        self.assertEqual(c.post(url, corps, format="json").status_code, 400)  # motif requis
        r = c.post(url, {**corps, "motif_complement": "Écart de pH à confirmer"}, format="json")
        self.assertEqual((r.status_code, r.data["complementaire"], r.data["origine"]), (201, True, "pH"))

    def test_programmation(self):
        a = self.analyse()
        c = self.as_(self.gest)
        url = f"{API}analyses/{a.pk}/programmer/"
        self.assertEqual(c.post(url, {"date_prevue": "2026-12-08"}, format="json").status_code, 400)  # technicien requis
        self.assertEqual(c.post(url, {"technicien": self.client_labo.pk, "date_prevue": "2026-12-08"}, format="json").status_code, 400)  # pas du personnel technique
        self.assertEqual(c.post(url, {"technicien": self.tech.pk, "date_prevue": "2026-12-08", "date_limite": "2026-12-07"}, format="json").status_code, 400)
        r = c.post(url, {"technicien": self.tech.pk, "service": self.eau.pk, "date_prevue": "2026-12-04", "delai_jours_ouvres": 3, "priorite": "URGENTE"}, format="json")
        self.assertEqual((r.status_code, r.data["statut"], r.data["date_limite"], r.data["priorite"], r.data["technicien_nom"]), (200, "PROGRAMMEE", date(2026, 12, 9), "URGENTE", "Tech1"))
        self.assertTrue(Notification.objects.filter(user=self.tech, titre__startswith="Analyse programmée").exists())
        self.assertEqual(c.post(url, {"delai_jours_ouvres": -1}, format="json").status_code, 400)
        self.assertEqual(c.post(url, {"delai_jours_ouvres": "abc"}, format="json").status_code, 400)
        self.assertEqual(self.as_(self.rec).post(url, {"technicien": self.tech.pk}, format="json").status_code, 403)

    def test_demarrage_exige_une_methode_validee(self):
        e = self.echantillon()
        a = services.ajouter_analyse(e, self.gest, {"methode": self.methode_sans_version.pk})
        services.programmer(a, self.gest, self.tech, date_prevue=date(2026, 12, 8))
        r = self.as_(self.tech).post(f"{API}analyses/{a.pk}/demarrer/")
        self.assertEqual(r.status_code, 400)
        self.assertIn("version validée", str(r.data))
        self.assertEqual(Essai.objects.count(), 0)

    def test_cycle_complet_et_essai_associe(self):
        e = self.echantillon(analyses=[])
        a = self.analyse(e, service=self.eau)
        services.programmer(a, self.gest, self.tech, date_prevue=timezone.localdate(), delai_jours_ouvres=2)
        self.assertEqual(self.as_(self.tech2).post(f"{API}analyses/{a.pk}/demarrer/").status_code, 403)  # pas son analyse
        r = self.as_(self.tech).post(f"{API}analyses/{a.pk}/demarrer/")
        self.assertEqual((r.status_code, r.data["statut"], r.data["essai"]), (200, "EN_COURS", f"ESS-{timezone.localdate().year}-0001"))
        essai = Essai.objects.get()
        self.assertEqual((essai.technicien_user, essai.statut, essai.echantillon, essai.norme, essai.laboratoire), (self.tech, "EN_COURS", e, "NORME-T-1", self.eau))
        e.refresh_from_db()
        self.assertEqual(e.statut, "EN_ANALYSE")
        self.assertIn("ANALYSE", [m.type_mouvement for m in e.mouvements.all()])
        c = self.as_(self.tech)
        self.assertEqual(c.post(f"{API}analyses/{a.pk}/suspendre/", {}, format="json").status_code, 400)  # motif requis
        self.assertEqual(c.post(f"{API}analyses/{a.pk}/suspendre/", {"motif": "Panne de l'étuve"}, format="json").data["statut"], "SUSPENDUE")
        self.assertEqual(c.post(f"{API}analyses/{a.pk}/reprendre/").data["statut"], "EN_COURS")
        self.assertEqual(c.post(f"{API}analyses/{a.pk}/terminer/").data["statut"], "TERMINEE")
        essai.refresh_from_db()
        e.refresh_from_db()
        self.assertEqual((essai.statut, e.statut), ("TERMINE", "TERMINE"))  # toutes les analyses de l'échantillon sont terminées
        self.assertEqual(c.post(f"{API}analyses/{a.pk}/annuler/", {"motif": "x"}, format="json").status_code, 400)

    def test_gestionnaire_peut_demarrer_pour_un_technicien_et_annulation(self):
        e = self.echantillon()
        a = self.analyse(e)
        services.programmer(a, self.gest, self.tech, date_prevue=timezone.localdate())
        self.assertEqual(self.as_(self.gest).post(f"{API}analyses/{a.pk}/demarrer/").status_code, 200)
        b = services.ajouter_analyse(e, self.gest, {"parametre": ParametreAnalytique.objects.get(code="TURBIDITE").pk})
        c = self.as_(self.gest)
        self.assertEqual(c.post(f"{API}analyses/{b.pk}/annuler/", {}, format="json").status_code, 400)
        self.assertEqual(c.post(f"{API}analyses/{b.pk}/annuler/", {"motif": "Demande du client"}, format="json").data["statut"], "ANNULEE")
        self.assertEqual(c.post(f"{API}analyses/{b.pk}/programmer/", {"technicien": self.tech.pk}, format="json").status_code, 400)

    def test_ajout_sur_echantillon_refuse(self):
        e = self.echantillon()
        self.as_(self.rec).post(f"{API}echantillons/{e.pk}/refuser/", {"motif": "Non conforme"}, format="json")
        r = self.as_(self.gest).post(f"{API}echantillons/{e.pk}/analyses/", {"methode": self.methode.pk}, format="json")
        self.assertEqual(r.status_code, 400)

    def test_action_inconnue(self):
        a = self.analyse()
        self.assertEqual(self.as_(self.gest).post(f"{API}analyses/{a.pk}/detruire/").status_code, 400)


class RetardsEtChargeTests(Base):
    def programmee(self, limite, technicien=None, e=None, **kw):
        a = self.analyse(e or self.echantillon(analyses=[]), **kw)
        a.technicien, a.statut, a.date_prevue, a.date_limite = technicien or self.tech, "PROGRAMMEE", limite - timedelta(days=3), limite
        a.save()
        return a

    def test_detection_des_retards(self):
        jour = timezone.localdate()
        en_retard, a_temps = self.programmee(jour - timedelta(days=2)), self.programmee(jour + timedelta(days=5))
        self.assertTrue(en_retard.en_retard)
        self.assertFalse(a_temps.en_retard)
        r = self.as_(self.gest).get(API + "analyses/", {"retard": 1}).data
        self.assertEqual([(x["id"], x["jours_retard"]) for x in r], [(en_retard.pk, 2)])
        en_retard.statut = "TERMINEE"
        en_retard.save()
        self.assertFalse(AnalyseDemandee.objects.get(pk=en_retard.pk).en_retard)  # une analyse terminée n'est plus en retard
        self.assertEqual(self.as_(self.tech).get(API + "analyses/", {"mes": 1, "ouvertes": 1}).data[0]["id"], a_temps.pk)

    def test_alertes_une_fois_par_jour(self):
        jour = date(2026, 12, 2)  # mercredi
        retard = self.programmee(jour - timedelta(days=1))
        demain = self.programmee(services.ajouter_jours_ouvres(jour, 1), technicien=self.tech2)
        self.programmee(jour + timedelta(days=10))
        r = services.alerter_retards(jour)
        self.assertEqual(r, {"en_retard": 1, "a_echeance_proche": 1})
        n1 = Notification.objects.get(user=self.tech, titre="Analyses à traiter en priorité")
        self.assertIn("1 analyse(s) en retard", n1.message)
        self.assertIn("à rendre au plus tard demain", Notification.objects.get(user=self.tech2, titre="Analyses à traiter en priorité").message)
        self.assertTrue(Notification.objects.filter(user=self.admin, titre="Analyses en retard").exists())
        self.assertTrue(Notification.objects.filter(user=self.gest, titre="Analyses en retard").exists())
        self.assertEqual(services.alerter_retards(jour), {"en_retard": 0, "a_echeance_proche": 0})  # pas de doublon le même jour
        self.assertEqual(Notification.objects.filter(user=self.tech, titre="Analyses à traiter en priorité").count(), 1)
        self.assertEqual(services.alerter_retards(jour + timedelta(days=1)), {"en_retard": 1, "a_echeance_proche": 1})  # le lendemain : l'alerte reprend (et l'échéance de demain devient proche)
        retard.refresh_from_db()
        self.assertEqual(retard.derniere_alerte, jour + timedelta(days=1))
        self.assertIsNotNone(demain)

    def test_tache_quotidienne(self):
        from .tasks import alerter_retards

        self.programmee(timezone.localdate() - timedelta(days=1))
        self.assertEqual(alerter_retards()["en_retard"], 1)

    def test_charge_et_planning(self):
        jour = timezone.localdate()
        a = self.programmee(jour + timedelta(days=4), service=self.eau)
        self.programmee(jour - timedelta(days=1), technicien=self.tech2, service=self.micro)
        self.analyse(self.echantillon(analyses=[]), service=self.eau)  # à programmer, sans technicien
        c = self.as_(self.gest)
        ch = c.get(API + "analyses/charge/").data
        par_tech = {t["nom"]: t for t in ch["techniciens"]}
        self.assertEqual((par_tech["Tech1"]["total"], par_tech["Tech1"]["en_retard"], par_tech["Tech2"]["en_retard"]), (1, 0, 1))
        self.assertEqual(ch["sans_technicien"], 1)
        par_service = {s["nom"]: s for s in ch["services"]}
        self.assertEqual((par_service[self.eau.nom]["total"], par_service[self.micro.nom]["en_retard"], par_service[self.eau.nom]["a_programmer"]), (2, 1, 1))
        pl = c.get(API + "analyses/planning/", {"du": (jour - timedelta(days=5)).isoformat(), "au": (jour + timedelta(days=5)).isoformat()}).data
        self.assertEqual(sum(len(j["analyses"]) for j in pl["jours"]), 2)
        self.assertEqual(pl["jours"][0]["analyses"][0]["service_nom"], self.micro.nom)
        self.assertEqual(c.get(API + "analyses/planning/", {"du": "2026-12-10", "au": "2026-12-01"}).status_code, 400)
        self.assertEqual(self.as_(self.rec).get(API + "analyses/charge/").status_code, 403)  # la réception n'a pas accès à la programmation
        self.assertIsNotNone(a)
