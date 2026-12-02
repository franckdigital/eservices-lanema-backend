import re
import shutil
import tempfile
from datetime import date, timedelta
from decimal import Decimal

from django.contrib.auth.models import User
from django.core import mail
from django.core.files.uploadedfile import SimpleUploadedFile
from django.core.management import call_command
from django.test import TestCase, override_settings
from django.utils import timezone
from rest_framework.test import APIClient

from core.models import Direction, Document, DocumentLog, Notification, UserProfile
from dfir_assistance.models import DemandeAssistance, EnqueteSatisfaction, MissionAssistance
from dfir_elearning.models import CertificatFormation
from dfir_formations.models import DemandeFormation, Formation, InscriptionParticipant, SessionFormation
from dfir_participants.models import ContactEntreprise, EntrepriseDFIR, ParticipantDFIR
from dfir_recherche.models import ProjetRecherche
from dfir_socle.models import AffectationFonction
from dfir_socle.services import NOM_DFIR
from referentiels.models import ExerciceBudgetaire, Tiers
from revenue.models import Devis

from .models import CompteEntreprise, DemandePortail, PartageClient

API = "/api/dfir/portail/"
G = API + "gestion/"
MEDIA = tempfile.mkdtemp()
MDP = "Portail-LANEMA-2026!"


def creer(username, role, direction=None):
    u = User.objects.create_user(username, f"{username}@test.ci", "x", first_name=username.capitalize())
    UserProfile.objects.update_or_create(user=u, defaults={"role": role, "direction": direction})
    u.refresh_from_db()
    return u


@override_settings(MEDIA_ROOT=MEDIA, FRONTEND_BASE_URL="https://eservices.test")
class Base(TestCase):
    @classmethod
    def setUpTestData(cls):
        call_command("setup_dfir_lot1", verbosity=0)
        cls.dfir = Direction.objects.get(nom=NOM_DFIR)
        cls.assistant = creer("assistant", "AGENT", cls.dfir)
        cls.chef = creer("chef", "CHEF_SERVICE", cls.dfir)
        cls.expert = creer("expert", "AGENT", cls.dfir)
        cls.directeur = creer("directeur", "DIRECTEUR", cls.dfir)
        for u, f in ((cls.assistant, "DFIR_AGENT_ADMIN"), (cls.chef, "DFIR_CHEF_FORMATION"), (cls.expert, "DFIR_EXPERT")):
            AffectationFonction.objects.create(user=u, fonction=f)
        cls.tiers = Tiers.objects.create(raison_sociale="Ciments du Sud", type_tiers="CLIENT")
        cls.ent = EntrepriseDFIR.objects.create(nom="Ciments du Sud", tiers=cls.tiers, ville="San Pedro")
        cls.contact = ContactEntreprise.objects.create(entreprise=cls.ent, nom="Mme Diomandé", fonction="Responsable qualité", email="qualite@ciments.ci", principal=True)
        cls.autre = EntrepriseDFIR.objects.create(nom="Énergie Lagunaire")
        cls.ex = ExerciceBudgetaire.objects.get_or_create(code="2026", defaults={"libelle": "2026", "date_debut": date(2026, 1, 1), "date_fin": date(2026, 12, 31), "statut": "OUVERT", "est_courant": True})[0]

    @classmethod
    def tearDownClass(cls):
        super().tearDownClass()
        shutil.rmtree(MEDIA, ignore_errors=True)

    def setUp(self):
        self.c = APIClient()
        mail.outbox = []

    def as_(self, u):
        self.c.force_authenticate(u)
        return self.c

    def inviter(self, ent=None, email="rh@ciments.ci", activer=True):
        ent = ent or self.ent
        r = self.as_(self.assistant).post(G + "comptes/", {"entreprise": ent.pk, "nom": "Awa Koné", "email": email, "contact": self.contact.pk if ent == self.ent else None}, format="json")
        self.assertEqual(r.status_code, 201, r.data)
        c = CompteEntreprise.objects.get(pk=r.data["id"])
        if activer:
            m = re.search(r"uid=([^&\s]+)&token=([^\s]+)", mail.outbox[-1].body)
            APIClient().post(API + "auth/mot-de-passe/", {"uid": m[1], "token": m[2], "new_password": MDP}, format="json")
        return c

    def client_de(self, compte):
        c = APIClient()
        r = c.post(API + "auth/login/", {"email": compte.user.email, "password": MDP}, format="json")
        self.assertEqual(r.status_code, 200, r.data)
        c.credentials(HTTP_AUTHORIZATION=f"Bearer {r.data['tokens']['access']}")
        return c

    def devis(self, tiers=None, statut="VALIDE", numero="DV-T-1"):
        return Devis.objects.create(numero=numero, exercice=self.ex, tiers=tiers or self.tiers, direction=self.dfir, objet="Formation métrologie", statut=statut,
                                    montant_ht=Decimal("400000"), montant_tva=Decimal("72000"), montant_ttc=Decimal("472000"), cree_par=self.assistant)

    def document(self, conf="interne", titre="Programme de formation"):
        return Document.objects.create(titre=titre, auteur=self.assistant, confidentialite=conf, fichier=SimpleUploadedFile("programme.pdf", b"%PDF-1.4 programme"), type_fichier="pdf")


class ComptesTests(Base):
    def test_invitation_activation_et_connexion(self):
        c = self.inviter(activer=False)
        self.assertFalse(c.user.has_usable_password())
        self.assertEqual(len(mail.outbox), 1)
        self.assertIn("https://eservices.test/dfir/entreprise/mot-de-passe?uid=", mail.outbox[0].body)
        self.assertEqual(APIClient().post(API + "auth/login/", {"email": "rh@ciments.ci", "password": MDP}, format="json").status_code, 401)  # pas encore activé
        m = re.search(r"uid=([^&\s]+)&token=([^\s]+)", mail.outbox[0].body)
        faible = APIClient().post(API + "auth/mot-de-passe/", {"uid": m[1], "token": m[2], "new_password": "123"}, format="json")
        self.assertEqual(faible.status_code, 400)
        ok = APIClient().post(API + "auth/mot-de-passe/", {"uid": m[1], "token": m[2], "new_password": MDP}, format="json")
        self.assertEqual(ok.status_code, 200, ok.data)
        self.assertEqual(APIClient().post(API + "auth/mot-de-passe/", {"uid": m[1], "token": m[2], "new_password": MDP + "x"}, format="json").status_code, 400)  # lien à usage unique
        cl = self.client_de(c)
        moi = cl.get(API + "moi/").data
        self.assertEqual((moi["entreprise"]["nom"], moi["fonction"]), ("Ciments du Sud", "Responsable qualité"))
        c.refresh_from_db()
        self.assertIsNotNone(c.derniere_connexion)

    def test_invitation_controlee(self):
        self.inviter()
        post = lambda **d: self.as_(self.assistant).post(G + "comptes/", {"entreprise": self.ent.pk, "nom": "X Y", "email": "autre@ciments.ci", **d}, format="json")  # noqa: E731
        self.assertEqual(post(email="rh@ciments.ci").status_code, 400)  # adresse déjà utilisée
        self.assertEqual(post(email="assistant@test.ci").status_code, 400)  # compte du personnel
        self.assertEqual(post(email="pas-une-adresse").status_code, 400)
        self.assertEqual(post(nom="").status_code, 400)
        self.assertEqual(post(contact=ContactEntreprise.objects.create(entreprise=self.autre, nom="Autre").pk).status_code, 400)  # contact d'une autre entreprise
        self.assertEqual(self.as_(self.expert).post(G + "comptes/", {"entreprise": self.ent.pk, "nom": "X Y", "email": "z@ciments.ci"}, format="json").status_code, 403)

    def test_desactivation_reinitialisation_et_isolement_des_comptes(self):
        c = self.inviter()
        self.assertEqual(self.as_(self.assistant).post(f"{G}comptes/{c.pk}/desactiver/").status_code, 200)
        self.assertEqual(APIClient().post(API + "auth/login/", {"email": c.user.email, "password": MDP}, format="json").status_code, 401)
        self.as_(self.assistant).post(f"{G}comptes/{c.pk}/reactiver/")
        self.client_de(c)
        mail.outbox = []
        APIClient().post(API + "auth/mot-de-passe/", {"email": c.user.email}, format="json")
        self.assertEqual(len(mail.outbox), 1)
        mail.outbox = []
        rep = APIClient().post(API + "auth/mot-de-passe/", {"email": "inconnu@ciments.ci"}, format="json")
        self.assertEqual((rep.status_code, len(mail.outbox)), (200, 0))  # même réponse : pas de divulgation
        self.assertEqual(self.as_(self.assistant).post(f"{G}comptes/{c.pk}/renvoyer/").status_code, 400)  # déjà activé
        # séparation des mondes : le personnel n'entre pas dans le portail, le client n'entre pas dans la gestion
        self.assertEqual(self.as_(self.assistant).get(API + "moi/").status_code, 403)
        cl = self.client_de(c)
        self.assertEqual(cl.get(G + "comptes/").status_code, 403)
        self.assertEqual(cl.post(G + "partages/", {}, format="json").status_code, 403)
        self.assertEqual(APIClient().get(API + "moi/").status_code, 401)


class EspaceEntrepriseTests(Base):
    def test_dossiers_limites_a_l_entreprise(self):
        compte = self.inviter()
        f = Formation.objects.create(reference="F1", titre="Métrologie de base")
        s = SessionFormation.objects.create(formation=f, entreprise=self.ent, date_debut=timezone.now(), code="S-1", statut="PLANIFIEE")
        SessionFormation.objects.create(formation=f, entreprise=self.autre, date_debut=timezone.now(), code="S-2")
        inter = SessionFormation.objects.create(formation=f, date_debut=timezone.now(), code="S-3", statut="EN_COURS")  # inter-entreprises : un collaborateur inscrit
        p = ParticipantDFIR.objects.create(nom="Yao", entreprise=self.ent)
        InscriptionParticipant.objects.create(session=inter, participant=p, statut="INSCRIT")
        MissionAssistance.objects.create(reference="MA-1", entreprise=self.ent, objet="Audit", statut="OM_VALIDATION")  # en préparation : non visible
        MissionAssistance.objects.create(reference="MA-2", entreprise=self.ent, objet="Diagnostic", statut="RAPPORT_VALIDATION")
        MissionAssistance.objects.create(reference="MA-3", entreprise=self.autre, objet="Autre", statut="EN_COURS")
        ProjetRecherche.objects.create(reference="PR-1", titre="Étude des eaux", entreprise=self.ent, statut="EN_COURS")
        ProjetRecherche.objects.create(reference="PR-2", titre="Proposition", entreprise=self.ent, statut="PROPOSE")
        r = self.client_de(compte).get(API + "dossiers/").data
        self.assertEqual({d["reference"] for d in r}, {"S-1", "S-3", "MA-2", "PR-1"})
        statuts = {d["reference"]: d["statut"] for d in r}
        self.assertEqual((statuts["MA-2"], statuts["S-1"], statuts["PR-1"]), ("Rapport en cours", "Planifiée", "En cours"))  # libellés pour le client
        self.assertEqual({d["reference"]: d["detail"] for d in r}["S-3"], "1 collaborateur(s) inscrit(s)")
        self.assertNotIn("couts", str(r))
        self.assertIsNotNone(s)

    def test_demande_de_formation_depuis_le_portail(self):
        compte = self.inviter()
        cl = self.client_de(compte)
        f = Formation.objects.create(reference="F2", titre="Incertitudes", actif=True)
        r = cl.post(API + "demandes/", {"type": "formation", "intitule": "Formation incertitudes", "besoin": "Former 6 techniciens", "nombre_participants": 6, "formation": f.pk,
                                       "lieu_souhaite": "SITE_CLIENT", "periode_souhaitee": "Février 2027"}, format="json")
        self.assertEqual(r.status_code, 201, r.data)
        d = DemandeFormation.objects.get(numero=r.data["numero"])
        self.assertEqual((d.statut, d.origine, d.entreprise, d.cree_par, d.contact_nom, d.formation), ("BROUILLON", "ENTREPRISE", self.ent, compte.user, "Mme Diomandé", f))
        self.assertTrue(DemandePortail.objects.filter(demande_formation=d, compte=compte).exists())
        self.assertTrue(Notification.objects.filter(user=self.assistant, contenu__contains=d.numero).exists())  # l'équipe est avertie
        mes = cl.get(API + "demandes/").data
        self.assertEqual((mes["demandes"][0]["statut"], mes["demandes"][0]["portail"]), ("Reçue", True))
        self.assertTrue(any(x["id"] == f.pk for x in mes["catalogue"]))
        DemandeFormation.objects.filter(pk=d.pk).update(statut="REJETEE", motif="Hors périmètre")
        x = cl.get(API + "demandes/").data["demandes"][0]
        self.assertEqual((x["statut"], x["motif"]), ("Non retenue", "Hors périmètre"))
        self.assertEqual(self.as_(self.assistant).get(G + "demandes/").data[0]["numero"], d.numero)
        for mauvais in ({"intitule": "", "besoin": "x"}, {"intitule": "x", "besoin": ""}, {"intitule": "x", "besoin": "y", "nombre_participants": 0}, {"intitule": "x", "besoin": "y", "nombre_participants": "abc"}):
            self.assertEqual(cl.post(API + "demandes/", {"type": "formation", **mauvais}, format="json").status_code, 400, mauvais)
        self.assertEqual(cl.post(API + "demandes/", {"type": "autre"}, format="json").status_code, 400)

    def test_demande_d_assistance_et_isolement(self):
        compte = self.inviter()
        cl = self.client_de(compte)
        r = cl.post(API + "demandes/", {"type": "assistance", "objet": "Préparation à l'accréditation", "besoin": "Audit à blanc du laboratoire", "lieu": "San Pedro"}, format="json")
        self.assertEqual(r.status_code, 201, r.data)
        d = DemandeAssistance.objects.get(numero=r.data["numero"])
        self.assertEqual((d.entreprise, d.contact, d.statut), (self.ent, self.contact, "BROUILLON"))
        DemandeAssistance.objects.create(entreprise=self.autre, objet="Autre entreprise", besoin="x", numero="DA-X")
        self.assertEqual([x["objet"] for x in cl.get(API + "demandes/").data["demandes"]], ["Préparation à l'accréditation"])


class PartagesTests(Base):
    def test_partage_de_devis_controle(self):
        compte = self.inviter()
        d = self.devis()
        r = self.as_(self.assistant).post(G + "partages/", {"entreprise": self.ent.pk, "devis": d.pk, "message": "Suite à notre échange"}, format="json")
        self.assertEqual(r.status_code, 201, r.data)
        self.assertEqual(self.as_(self.assistant).post(G + "partages/", {"entreprise": self.ent.pk, "devis": d.pk}, format="json").status_code, 400)  # déjà partagé
        autre_tiers = Tiers.objects.create(raison_sociale="Autre client", type_tiers="CLIENT")
        self.assertEqual(self.as_(self.assistant).post(G + "partages/", {"entreprise": self.ent.pk, "devis": self.devis(autre_tiers, numero="DV-T-2").pk}, format="json").status_code, 400)
        self.assertEqual(self.as_(self.assistant).post(G + "partages/", {"entreprise": self.ent.pk, "devis": self.devis(statut="BROUILLON", numero="DV-T-3").pk}, format="json").status_code, 400)
        self.assertEqual(self.as_(self.assistant).post(G + "partages/", {"entreprise": self.autre.pk, "devis": d.pk}, format="json").status_code, 400)  # entreprise sans fiche client
        self.assertTrue(Notification.objects.filter(user=compte.user, contenu__contains="DV-T-1").exists())
        cl = self.client_de(compte)
        liste = cl.get(API + "devis/").data
        self.assertEqual((len(liste), liste[0]["numero"], liste[0]["montant_ttc"], liste[0]["statut"]), (1, "DV-T-1", Decimal("472000"), "Validé"))
        pdf = cl.get(f"{API}devis/{d.pk}/pdf/")
        self.assertEqual((pdf.status_code, pdf.content[:4]), (200, b"%PDF"))
        # un autre client ne voit rien
        autre = self.inviter(self.autre, "rh@energie.ci")
        cl2 = self.client_de(autre)
        self.assertEqual(cl2.get(API + "devis/").data, [])
        self.assertEqual(cl2.get(f"{API}devis/{d.pk}/pdf/").status_code, 404)
        Devis.objects.filter(pk=d.pk).update(statut="ANNULE")
        self.assertEqual(cl.get(API + "devis/").data, [])  # un devis annulé disparaît du portail

    def test_documents_partages_et_telechargement_trace(self):
        compte = self.inviter()
        doc, secret = self.document(), self.document("confidentiel", "Note interne")
        self.assertEqual(self.as_(self.assistant).post(G + "partages/", {"entreprise": self.ent.pk, "document": secret.pk}, format="json").status_code, 400)
        self.assertEqual(self.as_(self.assistant).post(G + "partages/", {"entreprise": self.ent.pk, "document": doc.pk}, format="json").status_code, 201)
        cl = self.client_de(compte)
        self.assertEqual([x["titre"] for x in cl.get(API + "documents/").data], ["Programme de formation"])
        r = cl.get(f"{API}documents/{doc.pk}/telecharger/")
        self.assertEqual((r.status_code, b"".join(r.streaming_content)), (200, b"%PDF-1.4 programme"))
        self.assertTrue(DocumentLog.objects.filter(document=doc, utilisateur=compte.user, details__contains="portail").exists())
        self.assertEqual(cl.get(f"{API}documents/{secret.pk}/telecharger/").status_code, 404)  # non partagé
        autre = self.client_de(self.inviter(self.autre, "rh@energie.ci"))
        self.assertEqual(autre.get(f"{API}documents/{doc.pk}/telecharger/").status_code, 404)
        pid = PartageClient.objects.get().pk
        self.assertEqual(self.as_(self.assistant).delete(f"{G}partages/{pid}/").status_code, 204)  # le retrait est immédiat
        self.assertEqual(cl.get(API + "documents/").data, [])

    def test_partageables_limites_au_client(self):
        self.devis()
        self.devis(Tiers.objects.create(raison_sociale="Autre client", type_tiers="CLIENT"), numero="DV-T-2")
        self.document(), self.document("confidentiel", "Secret")
        r = self.as_(self.assistant).get(G + "partageables/", {"entreprise": self.ent.pk}).data
        self.assertEqual([d["libelle"].split(" ")[0] for d in r["devis"]], ["DV-T-1"])  # que les devis de cette entreprise
        self.assertEqual(len(r["documents"]), 0)  # le document n'est pas dans l'espace DFIR : rien à proposer
        self.assertEqual(self.as_(self.expert).get(G + "partageables/", {"entreprise": self.ent.pk}).status_code, 403)


class AttestationsEtEvaluationsTests(Base):
    def certificat(self, ent, numero="CERT-1", annule=False):
        f = Formation.objects.create(reference=f"F-{numero}", titre="Métrologie de base")
        s = SessionFormation.objects.create(formation=f, date_debut=timezone.now(), code=f"S-{numero}")
        i = InscriptionParticipant.objects.create(session=s, participant=ParticipantDFIR.objects.create(nom="Kouassi", prenom="Ange", entreprise=ent), statut="INSCRIT")
        return CertificatFormation.objects.create(inscription=i, numero=numero, annule=annule)

    def test_attestations_de_l_entreprise_uniquement(self):
        compte = self.inviter()
        mien, _, _ = self.certificat(self.ent), self.certificat(self.autre, "CERT-2"), self.certificat(self.ent, "CERT-3", annule=True)
        cl = self.client_de(compte)
        liste = cl.get(API + "attestations/").data
        self.assertEqual([(a["numero"], a["participant"]) for a in liste], [("CERT-1", "Ange Kouassi")])
        self.assertIn("/dfir/verifier-certificat/", liste[0]["verification"])
        pdf = cl.get(f"{API}attestations/{mien.pk}/pdf/")
        self.assertEqual((pdf.status_code, pdf.content[:4]), (200, b"%PDF"))
        self.assertEqual(cl.get(f"{API}attestations/{CertificatFormation.objects.get(numero='CERT-2').pk}/pdf/").status_code, 404)

    def test_evaluations_a_remplir(self):
        compte = self.inviter()
        m = MissionAssistance.objects.create(reference="MA-E", entreprise=self.ent, objet="Audit", statut="TERMINEE")
        autre = MissionAssistance.objects.create(reference="MA-F", entreprise=self.autre, statut="TERMINEE")
        q = EnqueteSatisfaction.objects.create(mission=m, envoyee_le=timezone.now() - timedelta(days=2))
        EnqueteSatisfaction.objects.create(mission=autre, envoyee_le=timezone.now())
        cl = self.client_de(compte)
        r = cl.get(API + "evaluations/").data
        self.assertEqual((len(r), r[0]["repondu"], r[0]["chemin"]), (1, False, f"/dfir/assistance/satisfaction/{q.token}"))
        self.assertEqual(cl.get(API + "moi/").data["resume"]["evaluations_a_remplir"], 1)
        EnqueteSatisfaction.objects.filter(pk=q.pk).update(repondu_le=timezone.now(), note_globale=5)
        r = cl.get(API + "evaluations/").data
        self.assertEqual((r[0]["repondu"], r[0]["note"], r[0]["chemin"]), (True, 5, None))
