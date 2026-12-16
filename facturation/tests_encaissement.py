"""Écran Facturation du laboratoire : filtre des factures par statut et encaissement avec référence / preuve."""
import tempfile

from django.contrib.auth.models import User
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase, override_settings
from rest_framework.test import APIClient

from clients.models import ClientProfile
from facturation.models import BonCommande, Facture, Proforma

URL = "/api/labo/facturation/factures/"


@override_settings(MEDIA_ROOT=tempfile.mkdtemp())
class EncaissementFacturationTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.caisse = User.objects.create_user("facturation_test", password="x")
        ClientProfile.objects.create(user=cls.caisse, role="COMPTABLE")
        cls.client_labo = User.objects.create_user("client_test", password="x")
        ClientProfile.objects.create(user=cls.client_labo, role="CLIENT")

    def facture(self, numero, statut="EN_ATTENTE"):
        pf = Proforma.objects.create(numero=f"PF-{numero}", client=self.client_labo, montant_ttc=1000)
        bc = BonCommande.objects.create(numero=f"BC-{numero}", client=self.client_labo, proforma=pf, statut="SIGNE_CLIENT")
        return Facture.objects.create(numero=f"FAC-{numero}", client=self.client_labo, proforma=pf, bon_commande=bc,
                                      montant_ttc=1000, statut=statut)

    def setUp(self):
        self.api = APIClient()
        self.api.force_authenticate(self.caisse)

    def test_onglets_filtrent_par_statut(self):
        self.facture("1", "EN_ATTENTE")
        self.facture("2", "RETARD")
        self.facture("3", "PAYEE")
        self.facture("4", "ENGAGEE")
        def numeros(statut):
            data = self.api.get(URL, {"statut": statut}).data
            return sorted(f["numero"] for f in (data["results"] if isinstance(data, dict) else data))

        self.assertEqual(numeros("PAYEE"), ["FAC-3"])
        self.assertEqual(numeros("EN_ATTENTE,RETARD"), ["FAC-1", "FAC-2"])
        self.assertEqual(numeros("ENGAGEE"), ["FAC-4"])

    def test_reference_ou_preuve_exigee(self):
        f = self.facture("5")
        r = self.api.post(f"{URL}{f.id}/encaisser/", {"mode_paiement": "COMPTANT"}, format="multipart")
        self.assertEqual(r.status_code, 400)
        f.refresh_from_db()
        self.assertEqual(f.statut, "EN_ATTENTE")

    def test_cheque_avec_preuve_jointe(self):
        f = self.facture("6")
        preuve = SimpleUploadedFile("cheque.png", b"\x89PNG\r\n\x1a\nfake", content_type="image/png")
        r = self.api.post(f"{URL}{f.id}/encaisser/", {"mode_paiement": "CHEQUE", "justificatif": preuve}, format="multipart")
        self.assertEqual(r.status_code, 200, r.data)
        f.refresh_from_db()
        self.assertEqual(f.statut, "PAYEE")
        self.assertTrue(f.justificatif_paiement.name.endswith(".png"))
        self.assertTrue(f.travaux_autorises)

    def test_bon_de_commande_avec_reference(self):
        f = self.facture("7")
        r = self.api.post(f"{URL}{f.id}/encaisser/", {"mode_paiement": "BON_COMMANDE", "reference_paiement": "BC-CLIENT-12"}, format="multipart")
        self.assertEqual(r.status_code, 200, r.data)
        f.refresh_from_db()
        self.assertEqual((f.statut, f.reference_paiement), ("ENGAGEE", "BC-CLIENT-12"))

    def test_preuve_de_type_refuse(self):
        f = self.facture("8")
        preuve = SimpleUploadedFile("virus.exe", b"MZ", content_type="application/octet-stream")
        r = self.api.post(f"{URL}{f.id}/encaisser/", {"mode_paiement": "CHEQUE", "justificatif": preuve}, format="multipart")
        self.assertEqual(r.status_code, 400)
