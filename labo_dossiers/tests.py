from django.core.files.uploadedfile import SimpleUploadedFile

from labo_circuit.tests import CircuitBase, signer
from labo_circuit import services as circuit_labo
from labo_fiches import traitement as trt
from labo_reception import services as reception
from labo_reception.models import AnalyseDemandee
from labo_referentiels.models import ParametreAnalytique
from qualite import circuit

from .models import DossierClient

API = "/api/labo/dossiers/"


class AnalysesAutomatiquesTests(CircuitBase):
    def test_reconnaissance_des_parametres_ecrits_sur_la_fet(self):
        trouves, inconnus = reception.reconnaitre_parametres("pH ; Conductivités, turbidité (NTU) et M-PH / goût bizarre")
        self.assertEqual([(m.code if m else None, p.code if p else None) for m, p, _ in trouves], [(None, "PH"), (None, "CONDUCTIVITE"), (None, "TURBIDITE"), ("M-PH", None)])
        self.assertEqual(inconnus, ["goût bizarre"])

    def test_analyses_creees_a_la_transmission(self):
        from demandes.models import DemandeDevis
        from facturation.models import DemandeAnalyse, Proforma
        from qualite.models import Echantillon
        from django.utils import timezone

        devis = DemandeDevis.objects.create(numero="DV-AUTO", client=self.client_user, type_analyse="Eau")
        pro = Proforma.objects.create(numero="PF-AUTO", client=self.client_user, demande_devis=devis)
        d = DemandeAnalyse.objects.create(numero="DA-AUTO", client=self.client_user, demande_devis=devis, proforma=pro)
        e = Echantillon.objects.create(designation="Eau", date_reception=timezone.localdate(), demande=d)
        f = circuit.creer_fiche(d, {"echantillons": [{"id": e.pk, "laboratoires": [self.eau.pk], "parametres": "pH, turbidité, paramètre xyz"}]}, self.rec)
        circuit.transmettre_au_laboratoire(f, self.rec)
        analyses = {(a.parametre.code if a.parametre_id else None, a.methode.code if a.methode_id else None, a.service, a.statut) for a in e.analyses.all()}
        self.assertEqual(analyses, {("PH", "M-PH", self.eau, "A_PROGRAMMER"), ("TURBIDITE", None, self.eau, "A_PROGRAMMER")})
        from notifications.models import Notification

        self.assertTrue(Notification.objects.filter(user=self.valideur, message__contains="2 analyse(s) à programmer").exists())
        self.assertTrue(Notification.objects.filter(user=self.valideur, message__contains="paramètre xyz").exists())
        # une nouvelle transmission ne crée pas de doublon
        self.assertEqual(reception.creer_analyses_depuis_fet(f, self.rec), {"creees": 0, "non_reconnus": [f"{e.code_echantillon} : paramètre xyz"]})
        self.assertEqual(AnalyseDemandee.objects.filter(echantillon=e).count(), 2)

    def test_parametres_repris_du_devis_si_la_fet_est_muette(self):
        from demandes.models import DemandeDevis, EchantillonPrevu
        from facturation.models import DemandeAnalyse, Proforma
        from qualite.models import Echantillon
        from django.utils import timezone

        devis = DemandeDevis.objects.create(numero="DV-DEV", client=self.client_user, type_analyse="Eau")
        EchantillonPrevu.objects.create(demande=devis, nom="Conductivité", quantite=1)
        pro = Proforma.objects.create(numero="PF-DEV", client=self.client_user, demande_devis=devis)
        d = DemandeAnalyse.objects.create(numero="DA-DEV", client=self.client_user, demande_devis=devis, proforma=pro)
        e = Echantillon.objects.create(designation="Eau", date_reception=timezone.localdate(), demande=d)
        f = circuit.creer_fiche(d, {"echantillons": [{"id": e.pk, "laboratoires": [self.eau.pk]}]}, self.rec)
        circuit.transmettre_au_laboratoire(f, self.rec)
        self.assertEqual(e.analyses.get().parametre, ParametreAnalytique.objects.get(code="CONDUCTIVITE"))


class DossierClientTests(CircuitBase):
    def test_dossier_ouvert_avec_tous_les_documents(self):
        f, e = self.fet()
        dossier = DossierClient.objects.get(client=self.client_user)
        self.assertEqual((dossier.fet_origine, dossier.numero), (f, f"DOS-{self.client_user.client_profile.code_client}"))
        fs = self.analyser(e)
        trt.ajouter_piece(fs.traitement, SimpleUploadedFile("paillasse.pdf", b"%PDF-1.4"), self.tech, "PAILLASSE")
        circuit_labo.demander_complement(self.tech, f, {"objet": "Délai", "message": "Préciser le délai"})
        r = self.as_(self.rec).get(API + f"{dossier.pk}/")
        self.assertEqual(r.status_code, 200)
        types = {d["type"] for d in r.data["documents"]}
        self.assertTrue({"DEMANDE_DEVIS", "DEVIS", "FET", "REGISTRE", "TRAITEMENT", "PAILLASSE", "COMPLEMENT"} <= types, types)
        self.assertEqual(r.data["affaires"], [f.demande.demande_devis.numero])
        self.assertEqual(r.data["client"], "AGRO SARL")
        # filtres : type, texte, affaire
        r = self.c.get(API + f"{dossier.pk}/", {"type": "TRAITEMENT,PAILLASSE"})
        self.assertEqual({d["type"] for d in r.data["documents"]}, {"TRAITEMENT", "PAILLASSE"})
        r = self.c.get(API + f"{dossier.pk}/", {"q": "paillasse.pdf"})
        self.assertEqual([d["type"] for d in r.data["documents"]], ["PAILLASSE"])
        self.assertEqual(self.c.get(API + f"{dossier.pk}/", {"affaire": "AUTRE"}).data["documents"], [])
        # la réception consulte la fiche de traitement et le scan de paillasse depuis le dossier, sans pouvoir les modifier
        t = fs.traitement
        self.assertEqual(self.c.get(f"/api/labo/fiches/traitements/{t.pk}/pdf/").status_code, 200)
        self.assertEqual(self.c.get(f"/api/labo/fiches/traitements/{t.pk}/excel/").status_code, 200)
        piece = t.pieces.get()
        self.assertEqual(self.c.get(f"/api/labo/fiches/traitements/{t.pk}/pieces/{piece.pk}/").status_code, 200)
        self.assertEqual(self.c.delete(f"/api/labo/fiches/traitements/{t.pk}/pieces/{piece.pk}/").status_code, 403)
        # la facture n'apparaît qu'aux personnes qui voient la facturation (ici la réception) ; le technicien ne la voit pas
        from facturation.models import Facture

        Facture.objects.create(numero="FA-1", client=self.client_user, proforma=f.demande.proforma)
        self.assertIn("FACTURE", {d["type"] for d in self.c.get(API + f"{dossier.pk}/").data["documents"]})
        self.assertNotIn("FACTURE", {d["type"] for d in self.as_(self.tech).get(API + f"{dossier.pk}/").data["documents"]})

    def test_recherche_des_dossiers(self):
        f, e = self.fet()
        for q in ("AGRO", e.code_echantillon, f.numero, f.demande.numero):
            r = self.as_(self.rec).get(API, {"q": q})
            self.assertEqual([x["client"] for x in r.data], ["AGRO SARL"], q)
        self.assertEqual(self.c.get(API, {"q": "INCONNU"}).data, [])
        self.assertEqual(len(self.c.get(API, {"service": self.eau.pk}).data), 1)
        self.assertEqual(len(self.c.get(API, {"etat": "en_cours"}).data), 1)
        self.assertEqual(self.as_(self.client_user).get(API).status_code, 403)

    def test_dossiers_rattrapes_pour_les_fet_existantes(self):
        f, e = self.fet()
        DossierClient.objects.all().delete()
        r = self.as_(self.rec).get(API)
        self.assertEqual(len(r.data), 1)
        signer(self.tech)  # utilitaire importé, sans effet ici
