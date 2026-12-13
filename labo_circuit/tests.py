import io

from django.core.files.uploadedfile import SimpleUploadedFile
from django.utils import timezone
from rest_framework.exceptions import PermissionDenied, ValidationError

from clients.models import ClientProfile
from facturation.models import DemandeAnalyse
from labo_fiches import services as fiches
from labo_fiches import traitement as trt
from labo_fiches.tests import Base, staff
from labo_reception import services as reception
from notifications.models import Notification
from qualite import circuit
from qualite.models import Echantillon, RapportEssaiLabo

from . import envoi, services
from .models import DemandeComplement, EntreeRegistre, EnvoiRapport, ValidationResultats

API = "/api/labo/circuit/"


def png():
    from PIL import Image

    buf = io.BytesIO()
    Image.new("RGB", (240, 90), (20, 20, 120)).save(buf, "PNG")
    return SimpleUploadedFile("signature.png", buf.getvalue(), content_type="image/png")


def signer(u):
    p = u.client_profile
    p.signature_image = png()
    p.save()


class CircuitBase(Base):
    @classmethod
    def setUpTestData(cls):
        super().setUpTestData()
        cls.sd = staff("sousdirecteur", "SOUS_DIRECTEUR")
        cls.secretaire = staff("secretaire", "SECRETAIRE")
        cls.client_user = staff("client", "CLIENT")
        p = cls.client_user.client_profile
        p.raison_sociale, p.telephone = "AGRO SARL", "0707070707"
        p.save()
        cls.client_user.email = "contact@agro.ci"
        cls.client_user.save()

    def fet(self):
        """Demande d'analyse, échantillon, fiche d'exécution transmise et reçue par le service des eaux."""
        from demandes.models import DemandeDevis

        n = DemandeAnalyse.objects.count() + 1
        devis = DemandeDevis.objects.create(numero=f"DV-T-{n}", client=self.client_user, type_analyse="Analyse d'eau")
        from facturation.models import Proforma

        pro = Proforma.objects.create(numero=f"PF-T-{n}", client=self.client_user, demande_devis=devis, statut="ACCEPTEE")
        d = DemandeAnalyse.objects.create(numero=f"DA-T-{n}", client=self.client_user, demande_devis=devis, proforma=pro)
        e = Echantillon.objects.create(designation="Eau de forage", type_echantillon="Eau", date_reception=timezone.localdate(), demande=d)
        f = circuit.creer_fiche(d, {"echantillons": [{"id": e.pk, "laboratoires": [self.eau.pk], "parametres": "pH", "numero_lot": "L-12"}]}, self.rec)
        circuit.transmettre_au_laboratoire(f, self.rec)
        circuit.receptionner_labo(f, self.eau.pk, "CONFORME", "", self.tech)
        f.refresh_from_db()
        e.refresh_from_db()
        return f, e

    def analyser(self, e):
        """Le chef de service programme, le technicien démarre et remplit la fiche de traitement, puis vérifie la transcription."""
        a = e.analyses.get(methode=self.methode)  # créée automatiquement à la transmission de la FET (« pH »)
        reception.programmer(a, self.valideur, self.tech, self.eau, timezone.localdate(), delai_jours_ouvres=2)
        reception.demarrer(a, self.tech)
        fs = fiches.creer_fiche(self.tech, self.gabarit(), a)
        fiches.enregistrer(fs, self.tech, self.mesures("7.0", "7.2"))
        fiches.soumettre(fs, self.tech)
        return fs


class RegistreEtComplementsTests(CircuitBase):
    def test_registre_cree_a_la_reception_de_la_fet(self):
        f, e = self.fet()
        r = EntreeRegistre.objects.get(fiche=f)
        self.assertRegex(r.numero, r"^REG-LEE-\d{4}-0001$")
        self.assertEqual((r.client_raison_sociale, r.service, r.receptionne_par, r.acceptation), ("AGRO SARL", self.eau, self.tech, "CONFORME"))
        self.assertEqual((r.echantillons[0]["code"], r.echantillons[0]["parametres"], r.echantillons[0]["numero_lot"]), (e.code_echantillon, "pH", "L-12"))
        self.assertEqual(ValidationResultats.objects.get(suivi=r.suivi).statut, "EN_PREPARATION")

    def test_demande_de_complement_et_correction_de_la_fet(self):
        f, e = self.fet()
        with self.assertRaises(PermissionDenied):
            services.demander_complement(self.rec, f, {"objet": "x", "message": "y"})
        d = services.demander_complement(self.tech, f, {"type_demande": "ERREUR", "objet": "Lot erroné", "message": "Le n° de lot est L-21", "service": self.eau.pk, "echantillon": e.pk})
        self.assertRegex(d.numero, r"^DC-\d{4}-\d{4}$")
        self.assertTrue(Notification.objects.filter(user=self.rec, titre__contains=f.numero).exists())
        with self.assertRaisesMessage(ValidationError, "pas encore répondu"):
            services.cloturer_complement(d, self.tech)
        e.numero_lot = "L-21"
        e.save()
        services.repondre_complement(d, self.rec, "Lot corrigé sur la FET", fet_corrigee=True)
        self.assertEqual(EntreeRegistre.objects.get(fiche=f).echantillons[0]["numero_lot"], "L-21")
        self.assertTrue(Notification.objects.filter(user=self.tech, titre__contains=d.numero).exists())
        services.cloturer_complement(d, self.tech)
        self.assertEqual(d.statut, "CLOTUREE")

    def test_erreur_de_transcription_ouvre_une_demande(self):
        f, e = self.fet()
        fs = self.analyser(e)
        with self.assertRaisesMessage(ValidationError, "Décrivez"):
            trt.verifier_transcription(fs.traitement, self.tech, False, "")
        t, d = trt.verifier_transcription(fs.traitement, self.tech, False, "Le paramètre conductivité manque sur la FET")
        self.assertEqual((d.type_demande, d.echantillon, t.transcription_verifiee_le), ("ERREUR", e, None))
        v = ValidationResultats.objects.get(suivi__fiche=f)
        trt.verifier_transcription(t, self.tech, True)
        signer(self.tech)
        with self.assertRaisesMessage(ValidationError, "demande de complément"):
            services.soumettre(v, self.tech)


class ValidationTests(CircuitBase):
    def test_circuit_complet_jusqu_a_l_envoi_au_client(self):
        f, e = self.fet()
        e_ancien = Echantillon.objects.get(pk=e.pk)
        e_ancien.fiche_id = None  # copie antérieure au rattachement à la FET : la fiche de traitement doit relire le lien en base
        self.assertEqual(trt.traitement_pour(e_ancien, self.tech).fiche_travaux, f)
        fs = self.analyser(e)
        self.assertEqual(fs.traitement.fiche_travaux, f)
        v = ValidationResultats.objects.get(suivi__fiche=f)
        with self.assertRaisesMessage(ValidationError, "transcription vérifiée"):
            services.soumettre(v, self.tech)
        trt.verifier_transcription(fs.traitement, self.tech, True)
        with self.assertRaisesMessage(ValidationError, "signature scannée"):
            services.soumettre(v, self.tech)
        for u in (self.tech, self.valideur, self.sd):
            signer(u)
        services.soumettre(v, self.tech)
        self.assertEqual(v.statut, "A_VERIFIER")
        with self.assertRaisesMessage(ValidationError, "renvoi du chef"):
            fiches.reouvrir(fs, self.tech, "correction")
        with self.assertRaises(PermissionDenied):
            services.verifier(v, self.tech)
        services.verifier(v, self.valideur, "RAS")
        self.assertTrue(Notification.objects.filter(user=self.sd, titre__contains="à valider").exists())
        with self.assertRaises(PermissionDenied):  # le chef de service ne valide pas
            services.valider(v, self.valideur, "RECEPTION")
        # le sous-directeur renvoie au chef, qui renvoie au technicien
        services.renvoyer(v, self.sd, "Préciser l'unité")
        self.assertEqual(v.statut, "A_VERIFIER")
        services.renvoyer(v, self.valideur, "Refaire la lecture 2")
        self.assertEqual(v.statut, "A_CORRIGER")
        fiches.reouvrir(fs, self.tech, "Lecture 2 refaite")
        fiches.enregistrer(fs, self.tech, {"mesures": [{"valeur": "7.0"}, {"valeur": "7.1"}]})
        fiches.soumettre(fs, self.tech)
        services.soumettre(v, self.tech)
        services.verifier(v, self.valideur)
        services.valider(v, self.sd, "SECRETAIRE", "Bon pour édition")
        f.refresh_from_db()
        self.assertEqual((v.statut, v.destinataire_edition, f.statut), ("VALIDE", "SECRETAIRE", "RESULTATS_TRANSMIS"))
        self.assertTrue(Notification.objects.filter(user=self.secretaire, titre__contains="à éditer").exists())
        self.assertEqual([x.action for x in v.etapes.all()], ["SOUMISSION", "VERIFICATION", "RENVOI", "RENVOI", "SOUMISSION", "VERIFICATION", "VALIDATION"])
        # secrétariat : réception des résultats, page de garde, signature du Directeur, envoi
        c = self.as_(self.secretaire)
        self.assertEqual(c.post(f"/api/labo/qualite/fiches-travaux/{f.pk}/recevoir_resultats/", format="json").status_code, 200)
        rap = RapportEssaiLabo.objects.get(fiche=f)
        self.assertEqual(c.patch(f"/api/labo/qualite/rapports-essai/{rap.pk}/", {"directeur_nom": "M. le Directeur"}, format="json").status_code, 200)
        self.assertEqual(c.post(f"/api/labo/qualite/rapports-essai/{rap.pk}/editer/", format="json").status_code, 200)
        with self.assertRaisesMessage(ValidationError, "signé"):
            envoi.remettre_espace(RapportEssaiLabo.objects.get(pk=rap.pk), self.secretaire)
        self.assertEqual(c.post(f"/api/labo/qualite/rapports-essai/{rap.pk}/signer/", format="json").status_code, 200)
        rap.refresh_from_db()
        data = circuit.rapport_data(rap)
        self.assertEqual((data["validation"]["chef"]["nom"], data["validation"]["sous_directeur"]["nom"]), ("Valideur", "Sousdirecteur"))
        self.assertEqual(data["echantillons"][0]["resultats"][0]["resultat"], "7.1")  # résultat repris de la fiche de traitement
        from qualite.pdf_circuit import rapport_pdf

        self.assertTrue(rapport_pdf(rap).startswith(b"%PDF"))
        with self.assertRaisesMessage(ValidationError, "compte d'envoi"):
            envoi.envoyer_email(rap, self.secretaire, {})
        r = c.post(API + f"rapports/{rap.pk}/envoi/whatsapp/", format="json")
        self.assertEqual(r.status_code, 200, r.data)
        self.assertTrue(r.data["lien_whatsapp"].startswith("https://wa.me/2250707070707?text="))
        rap.refresh_from_db()
        f.refresh_from_db()
        self.assertEqual((rap.statut, f.statut, f.demande.statut), ("REMIS", "CLOTUREE", "RESULTATS_ENVOYES"))
        self.assertEqual(list(EnvoiRapport.objects.filter(rapport=rap).values_list("canal", flat=True)), ["WHATSAPP"])
        # traçabilité par le code unique de l'échantillon
        r = c.get(API + "tracabilite/", {"code": e.code_echantillon})
        etapes = [x["texte"] for x in r.data["evenements"]]
        self.assertTrue(any("Inscrit au registre" in x for x in etapes))
        self.assertTrue(any("Validé par le sous-directeur" in x for x in etapes))
        self.assertTrue(any("envoyé (WhatsApp)" in x for x in etapes))

    def test_transmission_directe_bloquee_et_api(self):
        f, e = self.fet()
        r = self.as_(self.tech).post(f"/api/labo/qualite/fiches-travaux/{f.pk}/transmettre_resultats/", {"laboratoire": self.eau.pk}, format="json")
        self.assertEqual(r.status_code, 400)
        self.assertIn("sous-directeur", r.data["detail"])
        r = self.c.get(API + "registre/", {"q": e.code_echantillon})
        self.assertEqual((r.status_code, len(r.data), r.data[0]["client"]), (200, 1, "AGRO SARL"))
        self.assertEqual(self.c.get(API + "registre/export/").status_code, 200)
        vid = self.c.get(API + "validations/").data[0]["id"]
        self.assertEqual(self.c.get(API + f"validations/{vid}/").data["preparation"]["pret"], False)
        r = self.c.post(API + "complements/", {"fiche": f.pk, "objet": "Délai", "message": "Délai de réalisation absent"}, format="json")
        self.assertEqual(r.status_code, 201)
        self.assertEqual(self.as_(self.rec).post(API + f"complements/{r.data['id']}/repondre/", {"reponse": "Délai : 5 jours"}, format="json").data["statut"], "REPONDUE")
        self.assertEqual(self.as_(self.client_user).get(API + "registre/").status_code, 403)
        # le module Qualité existant garde ses routes (non-conformités du laboratoire)
        self.assertEqual(self.as_(self.valideur).get("/api/labo/qualite/non-conformites/").status_code, 200)

    def test_televersement_de_plusieurs_fiches_de_paillasse(self):
        f, e = self.fet()
        fs = self.analyser(e)
        fichiers = [SimpleUploadedFile(f"paillasse_{i}.pdf", b"%PDF-1.4 scan", content_type="application/pdf") for i in range(3)]
        r = self.as_(self.tech).post(f"/api/labo/fiches/traitements/{fs.traitement_id}/pieces/", {"fichiers": fichiers, "type_piece": "PAILLASSE"}, format="multipart")
        self.assertEqual((r.status_code, r.data["nb_scans"]), (201, 3))
        r = self.c.post(f"/api/labo/fiches/traitements/{fs.traitement_id}/transcription/", {"conforme": True}, format="json")
        self.assertEqual((r.status_code, r.data["transcription_verifiee"]), (200, True))
