from datetime import timedelta

from django.contrib.auth.models import User
from django.core.management import call_command
from django.test import TestCase
from django.utils import timezone
from rest_framework.test import APIClient

from core.models import Direction, Service, UserProfile
from workflow import engine
from workflow.models import CircuitValidation, Delegation, EtapeCircuit, InstanceValidation

from . import services
from .models import AffectationFonction, DroitModule, Referentiel

API = "/api/dfir/socle/"


def creer(username, role, direction=None, **kw):
    u = User.objects.create_user(username, f"{username}@test.ci", "x", first_name=username.capitalize())
    UserProfile.objects.update_or_create(user=u, defaults={"role": role, "direction": direction, **kw})
    u.refresh_from_db()
    return u


def rows(r):
    return r.data["results"] if isinstance(r.data, dict) and "results" in r.data else r.data


class Base(TestCase):
    @classmethod
    def setUpTestData(cls):
        call_command("setup_dfir_lot1", verbosity=0)
        cls.dfir = Direction.objects.get(nom=services.NOM_DFIR)
        cls.autre = Direction.objects.create(nom="Autre direction")
        cls.directeur = creer("directeur", "DIRECTEUR", cls.dfir)
        cls.chef_f = creer("cheff", "CHEF_SERVICE", cls.dfir)
        cls.formateur = creer("formateur", "AGENT", cls.dfir)
        cls.agent = creer("agent", "AGENT", cls.dfir)
        cls.etranger = creer("etranger", "AGENT", cls.autre)
        cls.admin = creer("admin", "ADMIN", cls.autre)
        AffectationFonction.objects.create(user=cls.chef_f, fonction="DFIR_CHEF_FORMATION")
        AffectationFonction.objects.create(user=cls.formateur, fonction="DFIR_FORMATEUR")

    def setUp(self):
        self.c = APIClient()

    def as_(self, u):
        self.c.force_authenticate(u)
        return self.c


class SocleTests(Base):
    def test_mise_en_place_relancable(self):
        self.assertEqual(Service.objects.filter(direction=self.dfir).count(), 3)
        self.assertEqual(DroitModule.objects.count(), 12 * 12)
        self.assertEqual(CircuitValidation.objects.filter(code__startswith="DFIR_").count(), 11)  # + rapport de recherche (Lot 4), tarif (Lot 10)
        self.assertTrue(Referentiel.objects.filter(type_referentiel="DOMAINE_FORMATION", libelle="Métrologie").exists())
        DroitModule.objects.filter(fonction="DFIR_FORMATEUR", module="FORMATIONS").update(niveau=2)
        r = services.mettre_en_place()
        self.assertEqual((r["services"], r["droits"], r["circuits"]), (0, 0, 0))
        self.assertEqual(DroitModule.objects.get(fonction="DFIR_FORMATEUR", module="FORMATIONS").niveau, 2)  # pas écrasé

    def test_fonctions_et_droits(self):
        self.assertEqual(services.fonctions_de(self.directeur), {"DFIR_DIRECTEUR"})  # implicite : directeur de la DFIR
        self.assertIn("DFIR_ADMIN", services.fonctions_de(self.admin))
        self.assertEqual(services.fonctions_de(self.etranger), set())
        self.assertEqual(services.niveau(self.chef_f, "FORMATIONS"), 3)
        self.assertEqual(services.niveau(self.chef_f, "ADMINISTRATION"), 0)
        self.assertEqual(services.niveau(self.formateur, "LMS"), 2)
        self.assertEqual(services.niveau(self.admin, "FINANCES"), 4)
        AffectationFonction.objects.create(user=self.agent, fonction="DFIR_EXPERT", date_fin=timezone.localdate() - timedelta(days=1))
        self.assertEqual(services.fonctions_de(self.agent), set())  # affectation échue
        AffectationFonction.objects.create(user=self.agent, fonction="DFIR_RESP_QUALITE")
        self.assertEqual(services.niveau(self.agent, "QUALITE"), 3)
        self.assertTrue(services.membre_dfir(self.agent))
        self.assertFalse(services.membre_dfir(self.etranger))

    def test_circuit_par_fonction_et_retards(self):
        c = CircuitValidation.objects.get(code="DFIR_DEMANDE_FORMATION")
        inst = engine.demarrer(c, objet_type="test.Demande", objet_id=1, objet_ref="DF-1", libelle="Formation métrologie", demandeur=self.agent)
        self.assertEqual(engine.peut_decider(self.directeur, inst)[0], False)  # étape 1 : chef Formation
        self.assertEqual(engine.peut_decider(self.chef_f, inst)[0], True)
        self.assertEqual([u.pk for u in engine.titulaires("FONCTION", self.agent, "DFIR_CHEF_FORMATION")], [self.chef_f.pk])
        InstanceValidation.objects.filter(pk=inst.pk).update(created_at=timezone.now() - timedelta(days=5))
        r = services.retards()
        self.assertEqual((len(r), r[0]["retard_jours"], r[0]["responsables"]), (1, 2, ["Cheff"]))
        engine.decider(inst, self.chef_f, "APPROUVE")
        self.assertEqual(services.retards(), [])  # nouvelle étape : le délai repart
        self.assertEqual(engine.peut_decider(self.chef_f, inst)[0], False)
        self.assertEqual(engine.peut_decider(self.directeur, inst)[0], True)
        # délégation de l'étape du directeur (délégable)
        Delegation.objects.create(delegant=self.directeur, delegataire=self.formateur, date_debut=timezone.localdate(), date_fin=timezone.localdate() + timedelta(days=5))
        ok, au_titre_de = engine.peut_decider(self.formateur, inst)
        self.assertEqual((ok, au_titre_de), (True, self.directeur))
        engine.decider(inst, self.formateur, "APPROUVE")
        inst.refresh_from_db()
        self.assertEqual(inst.statut, "APPROUVEE")

    def test_circuits_daaf_inchanges(self):
        e = EtapeCircuit.objects.create(circuit=CircuitValidation.objects.create(code="TEST", libelle="Test"), ordre=1, libelle="DAAF", approbateur="DAAF")
        self.assertEqual((e.fonction, e.delai_jours), ("", None))
        self.assertFalse(engine.est_qualifie(self.chef_f, "FONCTION", None, "CODE_INCONNU"))


class ApiTests(Base):
    def test_moi_et_droits(self):
        r = self.as_(self.chef_f).get(API + "moi/").data
        self.assertEqual(([f["code"] for f in r["fonctions"]], r["droits"]["FORMATIONS"], r["membre"]), (["DFIR_CHEF_FORMATION"], 3, True))
        self.assertEqual(self.as_(self.etranger).get(API + "moi/").data["membre"], False)
        self.assertEqual(self.as_(self.chef_f).get(API + "droits/").status_code, 403)  # pas d'accès à l'administration
        c = self.as_(self.directeur)
        m = c.get(API + "droits/").data
        self.assertEqual(m["matrice"]["DFIR_FORMATEUR"]["LMS"], 2)
        r = c.put(API + "droits/", [{"fonction": "DFIR_FORMATEUR", "module": "FORMATIONS", "niveau": 2}], format="json")
        self.assertEqual(r.data["matrice"]["DFIR_FORMATEUR"]["FORMATIONS"], 2)
        self.assertEqual(c.put(API + "droits/", [{"fonction": "DFIR_DIRECTEUR", "module": "ADMINISTRATION", "niveau": 3}], format="json").status_code, 400)
        self.assertEqual(c.put(API + "droits/", [{"fonction": "DFIR_ADMIN", "module": "LMS", "niveau": 1}], format="json").status_code, 400)
        self.assertEqual(c.put(API + "droits/", [{"fonction": "X", "module": "LMS", "niveau": 1}], format="json").status_code, 400)

    def test_affectations_et_agents(self):
        c = self.as_(self.directeur)
        r = c.post(API + "affectations/", {"user": self.agent.pk, "fonction": "DFIR_EXPERT"}, format="json")
        self.assertEqual(r.status_code, 201, r.content)
        self.assertEqual(c.post(API + "affectations/", {"user": self.agent.pk, "fonction": "DFIR_EXPERT"}, format="json").status_code, 400)  # doublon
        self.assertEqual(c.post(API + "affectations/", {"user": self.agent.pk, "fonction": "DFIR_FORMATEUR", "date_debut": "2026-05-01", "date_fin": "2026-01-01"}, format="json").status_code, 400)
        agents = {a["nom"]: a for a in c.get(API + "agents/").data}
        self.assertIn("DFIR_EXPERT", agents["Agent"]["fonctions"])
        self.assertNotIn("Etranger", agents)
        self.assertIn("Etranger", [a["nom"] for a in c.get(API + "agents/?search=etran").data])
        self.assertEqual(self.as_(self.chef_f).post(API + "affectations/", {"user": self.agent.pk, "fonction": "DFIR_ADMIN"}, format="json").status_code, 403)

    def test_referentiels_circuits_journal(self):
        c = self.as_(self.etranger)
        self.assertGreater(len(rows(c.get(API + "referentiels/?type=DOMAINE_FORMATION"))), 5)  # lecture pour les formulaires
        self.assertEqual(c.post(API + "referentiels/", {"type_referentiel": "UNITE", "code": "x", "libelle": "X"}, format="json").status_code, 403)
        c = self.as_(self.directeur)
        r = c.post(API + "referentiels/", {"type_referentiel": "UNITE", "code": "demi journee", "libelle": "Demi-journée"}, format="json")
        self.assertEqual((r.status_code, r.data["code"]), (201, "DEMI_JOURNEE"))
        self.assertEqual(c.delete(API + f"referentiels/{r.data['id']}/").status_code, 400)
        self.assertEqual(len(c.get(API + "referentiels/types/").data), 11)  # + compétences des intervenants (Lot 3)
        circuits = c.get(API + "circuits/").data
        e = circuits[0]["etapes"][0]
        r = c.patch(API + "circuits/", {"etape": e["id"], "delai_jours": 4, "fonction": "DFIR_AGENT_ADMIN"}, format="json")
        self.assertEqual((r.data["delai_jours"], r.data["fonction"]), (4, "DFIR_AGENT_ADMIN"))
        self.assertEqual(c.patch(API + "circuits/", {"etape": e["id"], "delai_jours": 200}, format="json").status_code, 400)
        daaf = EtapeCircuit.objects.create(circuit=CircuitValidation.objects.create(code="DEPENSE_X", libelle="X"), ordre=1, libelle="DAAF", approbateur="DAAF")
        self.assertEqual(c.patch(API + "circuits/", {"etape": daaf.pk, "delai_jours": 4}, format="json").status_code, 400)  # hors DFIR
        journal = c.get(API + "journal/").data
        self.assertTrue(any(j["modele"] == "workflow.EtapeCircuit" for j in journal))
        self.assertTrue(any(j["modele"] == "dfir_socle.Referentiel" for j in journal))
        self.assertEqual(self.as_(self.chef_f).get(API + "journal/").status_code, 403)
        self.assertEqual(self.as_(self.chef_f).get(API + "retards/").status_code, 200)
        self.assertEqual(self.as_(self.etranger).get(API + "retards/").status_code, 403)


# ====================================================================== Lot 11 : espace documentaire de la DFIR (dans la GED du LANEMA)
import shutil
import tempfile

from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import override_settings

from core.models import CategorieDocument, Document, DocumentVersion
from dfir_assistance.models import MissionAssistance
from dfir_participants.models import EntrepriseDFIR
from dfir_recherche import services as rsv
from dfir_recherche.models import ProjetRecherche, RapportRecherche

from . import ged

GED = "/api/ged/documents/"
GED_MEDIA = tempfile.mkdtemp()


def pdf(nom="doc.pdf", contenu=b"%PDF-1.4 test"):
    return SimpleUploadedFile(nom, contenu, content_type="application/pdf")


@override_settings(MEDIA_ROOT=GED_MEDIA)
class GedBase(TestCase):
    @classmethod
    def setUpTestData(cls):
        call_command("setup_dfir_lot1", verbosity=0)
        cls.dfir = Direction.objects.get(nom=services.NOM_DFIR)
        cls.autre = Direction.objects.create(nom="Autre direction")
        cls.directeur = creer("directeur", "DIRECTEUR", cls.dfir)
        cls.chef = creer("chef", "CHEF_SERVICE", cls.dfir)
        cls.gestionnaire = creer("gestion", "AGENT", cls.dfir)
        cls.formateur = creer("formateur", "AGENT", cls.dfir)
        cls.etranger = creer("etranger", "AGENT", cls.autre)
        cls.admin = creer("admin", "ADMIN", None)
        for u, f in ((cls.chef, "DFIR_CHEF_FORMATION"), (cls.gestionnaire, "DFIR_GESTIONNAIRE_FIN"), (cls.formateur, "DFIR_FORMATEUR")):
            AffectationFonction.objects.create(user=u, fonction=f)
        cls.cat = CategorieDocument.objects.get(nom="Attestations et certificats")
        cls.ent = EntrepriseDFIR.objects.create(nom="Ciments du Sud")
        cls.mission = MissionAssistance.objects.create(reference="MA-GED", entreprise=cls.ent)

    @classmethod
    def tearDownClass(cls):
        super().tearDownClass()
        shutil.rmtree(GED_MEDIA, ignore_errors=True)

    def setUp(self):
        self.c = APIClient()

    def as_(self, u):
        self.c.force_authenticate(u)
        return self.c

    def creer_doc(self, u, titre="Attestation", conf="interne", **extra):
        corps = {"titre": titre, "fichier": pdf(), "categorie": self.cat.pk, "confidentialite": conf, "espace": "dfir", **extra}
        r = APIClient()
        r.force_authenticate(u)
        return r.post(GED, corps, format="multipart")

    def ids(self, u, params=""):
        r = self.as_(u).get(GED + "?espace=dfir" + params)
        return {d["id"] for d in rows(r)}


class ClassementTests(GedBase):
    def test_arbre_de_classement_cree_et_relancable(self):
        racine = ged.racine()
        self.assertEqual(racine.nom, "DFIR")
        n = CategorieDocument.objects.count()
        self.assertEqual(ged.mettre_en_place_categories(), 0)  # idempotent
        self.assertEqual(CategorieDocument.objects.count(), n)
        chemins = {c["chemin"] for c in ged.categories()}
        self.assertIn("Formation › Attestations et certificats", chemins)
        self.assertIn("Assistance technique › Rapports de mission", chemins)
        self.assertTrue(all(c["duree_conservation_ans"] is None for c in ged.categories()))  # aucune durée légale inventée

    def test_references_selon_le_profil(self):
        r = self.as_(self.chef).get(API + "ged/references/")
        self.assertEqual((r.data["niveau"], r.data["peut_deposer"], r.data["peut_valider"]), (2, True, False))
        self.assertTrue(any(d["code"] == "convention" for d in r.data["dossiers"]))
        r = self.as_(self.formateur).get(API + "ged/references/")
        self.assertTrue(r.data["intervenant_seul"])
        self.assertEqual(self.as_(self.etranger).get(API + "ged/references/").status_code, 403)
        self.assertEqual(self.as_(self.directeur).get(API + "ged/references/").data["peut_valider"], True)


class DepotEtDroitsTests(GedBase):
    def test_depot_selon_les_droits(self):
        self.assertEqual(self.creer_doc(self.chef).status_code, 201)
        self.assertEqual(self.creer_doc(self.gestionnaire).status_code, 403)  # consultation seule
        self.assertEqual(self.creer_doc(self.formateur).status_code, 403)
        self.assertEqual(self.creer_doc(self.etranger).status_code, 403)  # autre direction : pas de dépôt dans l'espace DFIR
        self.assertEqual(self.creer_doc(self.admin).status_code, 201)  # administrateur de l'archive
        self.assertEqual(Document.objects.count(), 2)

    def test_categorie_hors_dfir_refusee_dans_l_espace_dfir(self):
        autre = CategorieDocument.objects.create(nom="Courrier")
        r = self.as_(self.chef).post(GED, {"titre": "x", "fichier": pdf(), "categorie": autre.pk, "espace": "dfir"}, format="multipart")
        self.assertEqual(r.status_code, 400)
        r = self.as_(self.chef).post(GED, {"titre": "sans catégorie", "fichier": pdf(), "espace": "dfir"}, format="multipart")
        self.assertEqual(r.status_code, 201)
        self.assertEqual(Document.objects.get(pk=r.data["id"]).categorie, ged.racine())

    def test_autres_documents_inchanges(self):
        autre = CategorieDocument.objects.create(nom="Courrier")
        r = self.as_(self.etranger).post(GED, {"titre": "Note", "fichier": pdf(), "categorie": autre.pk}, format="multipart")
        self.assertEqual(r.status_code, 201)
        self.assertNotIn(r.data["id"], self.ids(self.chef))  # hors espace DFIR

    def test_rattachement_a_un_dossier_et_recherche(self):
        r = self.creer_doc(self.chef, "Rapport d'audit", dossier_type="mission", dossier_id=self.mission.pk)
        self.assertEqual(r.status_code, 201, r.data)
        d = Document.objects.get(pk=r.data["id"])
        self.assertEqual((d.content_type.model, d.object_id), ("missionassistance", self.mission.pk))
        self.assertEqual(self.as_(self.chef).get(f"{GED}{d.pk}/").data["dossier"]["libelle"], "MA-GED · Ciments du Sud")
        self.assertEqual(self.ids(self.chef, f"&dossier_type=mission&dossier_id={self.mission.pk}"), {d.pk})
        self.assertEqual(self.ids(self.chef, "&dossier_type=mission&dossier_id=999999"), set())
        self.assertEqual(self.creer_doc(self.chef, dossier_type="mission", dossier_id=999999).status_code, 400)
        self.assertEqual(self.creer_doc(self.chef, dossier_type="inconnu", dossier_id=1).status_code, 400)
        self.assertEqual(rows(self.as_(self.chef).get(GED + "?search=audit&espace=dfir"))[0]["titre"], "Rapport d'audit")
        r = self.as_(self.chef).get(API + f"ged/dossiers/?type=mission")
        self.assertEqual(r.data[0]["id"], self.mission.pk)


class VisibiliteTests(GedBase):
    def test_visibilite_par_profil_et_confidentialite(self):
        interne = self.creer_doc(self.chef, "Interne", "interne").data["id"]
        public = self.creer_doc(self.chef, "Public", "public").data["id"]
        secret = self.creer_doc(self.chef, "Confidentiel", "confidentiel").data["id"]
        self.assertEqual(self.ids(self.directeur), {interne, public, secret})  # validation : voit le confidentiel
        self.assertEqual(self.ids(self.chef), {interne, public, secret})  # auteur
        self.assertEqual(self.ids(self.gestionnaire), {interne, public})
        self.assertEqual(self.ids(self.formateur), {public})  # intervenant seul : public uniquement
        self.assertEqual(self.ids(self.etranger), {public})
        self.assertEqual(self.as_(self.gestionnaire).get(f"{GED}{secret}/").status_code, 404)
        self.assertEqual(self.as_(self.formateur).get(f"{GED}{interne}/").status_code, 404)
        self.assertEqual(self.as_(self.gestionnaire).get(f"{GED}{interne}/").status_code, 200)
        self.assertEqual(self.as_(self.gestionnaire).get(f"{GED}{interne}/telecharger/").status_code, 200)
        self.assertEqual(self.ids(self.admin), {interne, public, secret})

    def test_acces_explicite_ouvre_le_document(self):
        d = self.creer_doc(self.chef, "Interne").data["id"]
        self.assertEqual(self.as_(self.chef).post(f"{GED}{d}/accorder_acces/", {"user_id": self.formateur.pk}, format="json").status_code, 403)  # niveau insuffisant
        self.assertEqual(self.as_(self.directeur).post(f"{GED}{d}/accorder_acces/", {"user_id": self.formateur.pk}, format="json").status_code, 201)
        self.assertEqual(self.ids(self.formateur), {d})

    def test_la_consultation_est_journalisee(self):
        d = self.creer_doc(self.chef).data["id"]
        self.as_(self.gestionnaire).get(f"{GED}{d}/")
        self.assertTrue(Document.objects.get(pk=d).logs.filter(action="consultation", utilisateur=self.gestionnaire).exists())

    def test_statistiques_de_l_espace(self):
        self.creer_doc(self.chef)
        autre = CategorieDocument.objects.create(nom="Courrier")
        self.as_(self.admin).post(GED, {"titre": "Hors DFIR", "fichier": pdf(), "categorie": autre.pk}, format="multipart")
        total = self.as_(self.directeur).get(GED + "stats/?espace=dfir").data
        self.assertEqual(total["total_documents"], 1)
        self.assertEqual(self.as_(self.admin).get(GED + "stats/").data["total_documents"], 2)


class CycleDeVieTests(GedBase):
    def test_validation_archivage_et_suppression_par_niveau(self):
        d = self.creer_doc(self.chef, "Attestation").data["id"]
        url = f"{GED}{d}/"
        c = self.as_(self.chef)
        self.assertEqual(c.post(url + "changer_statut/", {"statut": "en_validation"}, format="json").status_code, 200)  # dépôt : peut soumettre
        self.assertEqual(self.as_(self.chef).post(url + "changer_statut/", {"statut": "valide"}, format="json").status_code, 403)
        self.assertEqual(self.as_(self.chef).patch(url, {"statut": "diffuse"}, format="json").status_code, 403)  # pas de contournement par PATCH
        self.assertEqual(self.as_(self.directeur).post(url + "changer_statut/", {"statut": "valide"}, format="json").status_code, 200)
        self.assertEqual(self.as_(self.chef).post(url + "archiver/").status_code, 403)
        self.assertEqual(self.as_(self.chef).post(url + "creer_lien_partage/", {}, format="json").status_code, 403)
        self.assertEqual(self.as_(self.chef).post(url + "demander_destruction/", {"motif": "x"}, format="json").status_code, 403)

    def test_archivage_avec_duree_de_conservation_de_la_categorie(self):
        d = self.creer_doc(self.chef).data["id"]
        self.assertEqual(self.as_(self.chef).post(API + f"ged/categories/{self.cat.pk}/conservation/", {"duree_conservation_ans": 7}, format="json").status_code, 403)
        self.assertEqual(self.as_(self.directeur).post(API + f"ged/categories/{self.cat.pk}/conservation/", {"duree_conservation_ans": 0}, format="json").status_code, 400)
        self.assertEqual(self.as_(self.directeur).post(API + f"ged/categories/{self.cat.pk}/conservation/", {"duree_conservation_ans": 7}, format="json").status_code, 200)
        r = self.as_(self.directeur).post(f"{GED}{d}/archiver/")
        self.assertEqual(r.status_code, 200, r.data)
        doc = Document.objects.get(pk=d)
        self.assertEqual((doc.statut, doc.duree_conservation_ans, doc.date_destruction_prevue.year), ("archive", 7, timezone.localdate().year + 7))
        self.assertTrue(doc.certificat_archivage.numero_certificat)

    def test_suppression_auteur_ou_validation(self):
        d = self.creer_doc(self.chef).data["id"]
        self.assertEqual(self.as_(self.gestionnaire).delete(f"{GED}{d}/").status_code, 403)
        self.assertEqual(self.as_(self.chef).delete(f"{GED}{d}/").status_code, 204)  # l'auteur
        self.assertTrue(Document.objects.get(pk=d).est_supprime)

    def test_nouvelle_version_et_modification(self):
        d = self.creer_doc(self.chef).data["id"]
        url = f"{GED}{d}/"
        self.assertEqual(self.as_(self.gestionnaire).post(url + "nouvelle_version/", {"fichier": pdf("v2.pdf", b"%PDF v2")}, format="multipart").status_code, 403)
        r = self.as_(self.chef).post(url + "nouvelle_version/", {"fichier": pdf("v2.pdf", b"%PDF v2"), "commentaire": "Corrections"}, format="multipart")
        self.assertEqual((r.status_code, r.data["version"]), (200, 2))
        self.assertEqual(DocumentVersion.objects.filter(document_id=d).count(), 2)
        self.assertEqual(self.as_(self.gestionnaire).patch(url, {"titre": "Autre"}, format="json").status_code, 403)
        self.assertEqual(self.as_(self.chef).patch(url, {"titre": "Attestation corrigée"}, format="json").status_code, 200)


class DepotAutomatiqueTests(GedBase):
    def test_rapport_de_recherche_et_versions(self):
        p = ProjetRecherche.objects.create(reference="PR-G1", titre="Qualité des eaux", type_projet="ETUDE_TECHNIQUE")
        r = RapportRecherche.objects.create(projet=p, titre="Rapport intermédiaire")
        rsv.deposer_version(r, pdf("rapport.pdf", b"%PDF rapport v1"), self.chef, "Premier jet")
        docs = Document.objects.filter(object_id=p.pk, content_type__model="projetrecherche")
        self.assertEqual(docs.count(), 1)
        d = docs.get()
        self.assertEqual((d.titre, d.categorie.nom, d.version, d.auteur), ("Rapport : Rapport intermédiaire", "Rapports de recherche", 1, self.chef))
        rsv.deposer_version(r, pdf("rapport2.pdf", b"%PDF rapport v2"), self.chef)
        d.refresh_from_db()
        self.assertEqual((docs.count(), d.version), (1, 2))  # nouvelle version du même document, pas de doublon
        self.assertEqual(DocumentVersion.objects.filter(document=d).count(), 2)
        self.assertEqual(self.ids(self.directeur, f"&dossier_type=projet_recherche&dossier_id={p.pk}"), {d.pk})

    def test_depot_idempotent_et_rapport_de_mission(self):
        m = MissionAssistance.objects.create(reference="MA-G2", entreprise=self.ent, rapport_final=pdf("rapport_mission.pdf", b"%PDF mission"))
        m.save()
        m.save()  # enregistrements répétés : un seul document
        docs = Document.objects.filter(content_type__model="missionassistance", object_id=m.pk)
        self.assertEqual((docs.count(), docs.get().categorie.nom), (1, "Rapports de mission"))

    def test_echec_du_depot_ne_bloque_pas_le_module(self):
        from unittest import mock

        with mock.patch("dfir_socle.ged.deposer", side_effect=RuntimeError("stockage indisponible")):
            m = MissionAssistance.objects.create(reference="MA-G3", entreprise=self.ent, rapport_final=pdf("r.pdf"))
        self.assertTrue(MissionAssistance.objects.filter(pk=m.pk).exists())
