import shutil
import tempfile
from datetime import date, timedelta
from decimal import Decimal

from django.contrib.auth.models import User
from django.core.management import call_command
from django.test import TestCase, override_settings
from django.utils import timezone
from rest_framework.exceptions import ValidationError
from rest_framework.test import APIClient

from core.models import Direction, UserProfile
from dfir_assistance.models import DemandeAssistance, MissionAssistance
from dfir_formateurs.models import FormateurDFIR, LigneVacation, Vacation
from dfir_formations.models import Formation, SessionFormation
from dfir_participants.models import EntrepriseDFIR
from dfir_socle.models import AffectationFonction
from dfir_socle.services import NOM_DFIR
from expenses import services as dep
from referentiels.models import ExerciceBudgetaire, Tiers
from revenue import services as rsv
from revenue.models import Prestation, Tarif
from workflow import engine

from . import services
from .models import FactureDFIR, LienFinancierDFIR, PropositionTarif

API = "/api/dfir/finance/gestion/"
MEDIA = tempfile.mkdtemp()


def creer(username, role, direction=None):
    u = User.objects.create_user(username, f"{username}@test.ci", "x", first_name=username.capitalize())
    UserProfile.objects.update_or_create(user=u, defaults={"role": role, "direction": direction})
    u.refresh_from_db()
    return u


@override_settings(MEDIA_ROOT=MEDIA)
class Base(TestCase):
    @classmethod
    def setUpTestData(cls):
        call_command("setup_dfir_lot1", verbosity=0)
        call_command("setup_daaf_lot1", verbosity=0)
        j = timezone.localdate()
        ExerciceBudgetaire.objects.get_or_create(code=str(j.year), defaults={"libelle": f"Exercice {j.year}", "date_debut": date(j.year, 1, 1), "date_fin": date(j.year, 12, 31),
                                                                            "statut": "OUVERT", "est_courant": True})
        cls.dfir = Direction.objects.get(nom=NOM_DFIR)
        cls.daaf_dir = Direction.objects.get(nom="Direction Administrative et Financière - DAAF")
        cls.sf = Direction.objects.get(nom="DAAF — Service financier")
        cls.ac = Direction.objects.get(nom="Agence comptable")
        cls.directeur = creer("directeur", "DIRECTEUR", cls.dfir)
        cls.gestionnaire = creer("gestion", "AGENT", cls.dfir)
        cls.chef = creer("chef", "CHEF_SERVICE", cls.dfir)
        cls.expert = creer("expert", "AGENT", cls.dfir)
        cls.daaf = creer("daaf", "DIRECTEUR", cls.daaf_dir)
        cls.resp_sf = creer("respsf", "CHEF_SERVICE", cls.sf)
        cls.ac_dir = creer("acdir", "DIRECTEUR", cls.ac)
        for u, f in ((cls.gestionnaire, "DFIR_GESTIONNAIRE_FIN"), (cls.chef, "DFIR_CHEF_FORMATION"), (cls.expert, "DFIR_EXPERT")):
            AffectationFonction.objects.create(user=u, fonction=f)
        cls.tiers = Tiers.objects.create(raison_sociale="Ciments du Sud", type_tiers="CLIENT")
        cls.ent = EntrepriseDFIR.objects.create(nom="Ciments du Sud", tiers=cls.tiers)
        cls.ent_sans_tiers = EntrepriseDFIR.objects.create(nom="Petite entreprise")
        cls.presta = Prestation.objects.create(libelle="Métrologie de base", categorie="FORMATION", direction=cls.dfir, unite="participant")
        Tarif.objects.create(prestation=cls.presta, date_effet=date(2020, 1, 1), montant_ht=Decimal("100000"))
        cls.formation = Formation.objects.create(reference="F-T", titre="Métrologie de base", prestation=cls.presta)
        cls.interv = FormateurDFIR.objects.create(type_intervenant="EXTERNE", nom="Kone", categorie="EXPERT", tarif_horaire=Decimal("20000"))

    @classmethod
    def tearDownClass(cls):
        super().tearDownClass()
        shutil.rmtree(MEDIA, ignore_errors=True)

    def setUp(self):
        self.c = APIClient()

    def as_(self, u):
        self.c.force_authenticate(u)
        return self.c

    def session(self, **kw):
        return SessionFormation.objects.create(formation=self.formation, formateur=kw.pop("formateur", None), date_debut=timezone.now(), code=f"S-{SessionFormation.objects.count()}",
                                               entreprise=kw.pop("entreprise", self.ent), **kw)

    def devis_valide(self, s, qte=2, prix=100000):
        d = services.creer_devis(self.gestionnaire, "session", s, lignes=[{"prestation": self.presta.pk, "quantite": qte, "prix_unitaire_ht": prix}])
        services.agir_devis(d, self.gestionnaire, "soumettre")
        d.refresh_from_db()
        engine.decider(d.instance_validation, self.daaf, "APPROUVE")
        d.refresh_from_db()
        return d

    def titre_encaisse(self, d, montant=None):
        for code in ("envoyer", "accepter"):
            services.agir_devis(d, self.gestionnaire, code)
            d.refresh_from_db()
        t = rsv.emettre_depuis_devis(d, self.resp_sf)
        if montant:
            rsv.transmettre([t], self.resp_sf)
            rsv.prendre_en_charge(t, self.ac_dir)
            t.refresh_from_db()
            rsv.autoriser_acompte(t, True)
            rsv.encaisser(t, self.resp_sf, montant=Decimal(montant))
            t.refresh_from_db()
        return t


class DevisTests(Base):
    def test_devis_depuis_une_session_et_circuit_daaf(self):
        s = self.session()
        d = services.creer_devis(self.gestionnaire, "session", s, lignes=[{"prestation": self.presta.pk, "quantite": 3}])
        self.assertEqual((d.direction, d.tiers, d.statut, d.montant_ht), (self.dfir, self.tiers, "BROUILLON", Decimal("300000")))
        self.assertEqual(LienFinancierDFIR.objects.get(devis=d).session, s)
        syn = services.synthese("session", s)
        self.assertEqual((syn["prevu"], syn["facture"]), (0, 0))  # un brouillon n'est pas une recette prévue
        services.agir_devis(d, self.gestionnaire, "soumettre")
        d.refresh_from_db()
        self.assertEqual(d.statut, "EN_VALIDATION")
        engine.decider(d.instance_validation, self.daaf, "APPROUVE")
        d.refresh_from_db()
        self.assertEqual(d.statut, "VALIDE")
        self.assertEqual(services.synthese("session", s)["prevu"], d.montant_ttc)

    def test_quantite_par_defaut_et_client_obligatoire(self):
        s = self.session()
        s.inscriptions.create(participant=__import__("dfir_participants.models", fromlist=["ParticipantDFIR"]).ParticipantDFIR.objects.create(nom="A"), statut="INSCRIT")
        d = services.creer_devis(self.gestionnaire, "session", s)
        self.assertEqual(d.lignes.get().quantite, 1)
        s2 = self.session(entreprise=self.ent_sans_tiers)
        with self.assertRaises(ValidationError) as e:
            services.creer_devis(self.gestionnaire, "session", s2, lignes=[{"prestation": self.presta.pk}])
        self.assertIn("référentiel des tiers", str(e.exception.detail))
        s3 = self.session(entreprise=None)
        with self.assertRaises(ValidationError):
            services.creer_devis(self.gestionnaire, "session", s3, lignes=[{"prestation": self.presta.pk}])
        with self.assertRaises(ValidationError):  # aucune ligne et pas de prestation par défaut
            services.creer_devis(self.gestionnaire, "mission", MissionAssistance.objects.create(reference="MA-1", entreprise=self.ent))

    def test_droits_api_devis(self):
        s = self.session()
        corps = {"lignes": [{"prestation": self.presta.pk, "quantite": 1}]}
        url = API + f"activites/session/{s.pk}/devis/"
        self.assertEqual(self.as_(self.expert).post(url, corps, format="json").status_code, 403)  # sans accès FINANCES
        self.assertEqual(self.as_(self.chef).post(url, corps, format="json").status_code, 403)  # consultation seule
        r = self.as_(self.gestionnaire).post(url, corps, format="json")
        self.assertEqual(r.status_code, 201, r.data)
        self.assertEqual(r.data["statut"], "BROUILLON")
        self.assertEqual(self.as_(self.chef).get(API + "devis/").status_code, 200)
        r = self.as_(self.gestionnaire).post(API + f"devis/{r.data['id']}/agir/", {"action": "soumettre"}, format="json")
        self.assertEqual(r.data["statut"], "EN_VALIDATION")
        self.assertEqual(self.as_(self.gestionnaire).post(API + f"devis/{r.data['id']}/agir/", {"action": "accepter"}, format="json").status_code, 400)

    def test_pdf_du_devis(self):
        s = self.session()
        d = services.creer_devis(self.gestionnaire, "session", s, lignes=[{"prestation": self.presta.pk, "quantite": 2, "remise_pct": 10}], notes="Paiement à 30 jours")
        r = self.as_(self.gestionnaire).get(API + f"devis/{d.pk}/pdf/")
        self.assertEqual((r.status_code, r["Content-Type"]), (200, "application/pdf"))
        self.assertTrue(r.content.startswith(b"%PDF"))
        d2 = self.devis_valide(self.session())
        self.assertEqual(self.as_(self.daaf).get(f"/api/finance/recettes/devis/{d2.pk}/pdf/").status_code, 200)  # export disponible pour toutes les directions
        self.assertEqual(self.as_(self.expert).get(API + f"devis/{d.pk}/pdf/").status_code, 403)


class RecettesTests(Base):
    def test_prevu_facture_encaisse_et_reste(self):
        s = self.session()
        d = self.devis_valide(s, qte=2)  # 200 000 HT, TVA 18 %
        syn = services.synthese("session", s)
        self.assertEqual((syn["prevu"], syn["facture"], syn["encaisse"]), (Decimal("236000"), 0, 0))
        t = self.titre_encaisse(d, montant="100000")
        syn = services.synthese("session", s, detail=True)
        self.assertEqual((syn["facture"], syn["encaisse"], syn["reste"]), (Decimal("236000"), Decimal("100000"), Decimal("136000")))
        self.assertEqual(syn["produits_ht"], Decimal("200000"))
        self.assertEqual(syn["titres"][0]["numero"], t.numero)
        rec = services.recouvrement()
        self.assertEqual((rec["facture"], rec["encaisse"], rec["taux"]), (Decimal("236000"), Decimal("100000"), 42.4))

    def test_avoir_deduit_du_facture(self):
        s = self.session()
        d = self.devis_valide(s)
        t = self.titre_encaisse(d)
        t.avoirs.create(montant=Decimal("36000"), motif="Remise commerciale", statut="APPLIQUE")
        rsv.recalculer(t)
        syn = services.synthese("session", s)
        self.assertEqual(syn["facture"], Decimal("200000"))

    def test_titre_echu_et_ancienne_facture(self):
        s = self.session()
        t = self.titre_encaisse(self.devis_valide(s))
        t.date_echeance = timezone.localdate() - timedelta(days=12)
        t.save()
        FactureDFIR.objects.create(reference="F-OLD", type_prestation="FORMATION", session=s, entreprise=self.ent, montant_ht=50000, montant_ttc=59000, statut="PAYEE", date_emission=timezone.localdate())
        rec = services.recouvrement()
        self.assertEqual(rec["echu"], Decimal("236000"))
        self.assertEqual(rec["titres_echus"][0]["retard_jours"], 12)
        syn = services.synthese("session", s)
        self.assertEqual(syn["encaisse"], Decimal("59000"))  # l'historique est conservé
        self.assertEqual(syn["facture"], Decimal("295000"))

    def test_titre_hors_dfir_et_devis_refuse_refuses(self):
        s = self.session()
        autre = Direction.objects.create(nom="Autre direction")
        d = rsv.creer_devis(creer("chefautre", "DIRECTEUR", autre), tiers=self.tiers, direction=autre, objet="x", lignes=[{"libelle": "x", "quantite": 1, "prix_unitaire_ht": 10}])
        with self.assertRaises(ValidationError):
            services.rattacher(self.gestionnaire, "session", s, devis=d)
        refuse = services.creer_devis(self.gestionnaire, "session", s, lignes=[{"prestation": self.presta.pk}])
        refuse.statut = "REFUSE"
        refuse.save()
        self.assertEqual(services.synthese("session", s)["prevu"], 0)


class CoutsTests(Base):
    def vacation(self, s, heures="10"):
        v = Vacation.objects.create(intervenant=self.interv, periode_debut=timezone.localdate(), periode_fin=timezone.localdate(), objet="Vacation", statut="TRANSMISE")
        LigneVacation.objects.create(vacation=v, session=s, libelle="Séances", heures=Decimal(heures), tarif_horaire=Decimal("20000"))
        return v

    def dossier(self, type_depense="ACHAT", montant="50000", statut="BROUILLON"):
        d = dep.creer_dossier(self.gestionnaire, type_depense=type_depense, objet=f"Dossier {type_depense}", description="d", justification="j", montant_estime=Decimal(montant),
                              direction=self.dfir)
        if statut != "BROUILLON":
            d.statut = statut
            d.save()
        return d

    def test_vacations_et_categories(self):
        s = self.session()
        self.vacation(s)
        d = self.dossier("ACHAT", "50000", "ENGAGE")
        d.montant_engage = Decimal("45000")
        d.save()
        services.rattacher(self.gestionnaire, "session", s, dossier=d)
        d2 = self.dossier("FONCTIONNEMENT", "30000", "VALIDE")
        services.rattacher(self.gestionnaire, "session", s, dossier=d2)
        c = services.synthese("session", s, detail=True)["couts_detail"]
        self.assertEqual(c["par_categorie"]["VACATIONS"], Decimal("200000"))
        self.assertEqual(c["par_categorie"]["MATERIEL"], Decimal("45000"))  # l'engagé prime sur l'estimé
        self.assertEqual(c["par_categorie"]["LOGISTIQUE"], Decimal("30000"))
        self.assertEqual(c["total"], Decimal("275000"))

    def test_vacation_annulee_et_dossier_brouillon_exclus(self):
        s = self.session()
        v = self.vacation(s)
        v.statut = "ANNULEE"
        v.save()
        with self.assertRaises(ValidationError):
            services.rattacher(self.gestionnaire, "session", s, dossier=self.dossier())  # brouillon
        self.assertEqual(services.synthese("session", s)["couts"], 0)

    def test_frais_de_mission_repris_et_part_imputee(self):
        m = MissionAssistance.objects.create(reference="MA-C", entreprise=self.ent, statut="EN_COURS")
        m.dossier_frais = self.dossier("MISSION", "80000", "ENGAGE")
        m.dossier_frais.montant_engage = Decimal("80000")
        m.dossier_frais.save()
        m.save()
        self.assertEqual(services.synthese("mission", m, detail=True)["couts_detail"]["par_categorie"]["DEPLACEMENTS"], Decimal("80000"))
        s = self.session()
        s2 = self.session()
        d = self.dossier("PRESTATION", "100000", "VALIDE")
        services.rattacher(self.gestionnaire, "session", s, dossier=d, part_pct=60)
        with self.assertRaises(ValidationError):  # plus de 100 % imputés
            services.rattacher(self.gestionnaire, "session", s2, dossier=d, part_pct=50)
        services.rattacher(self.gestionnaire, "session", s2, dossier=d, part_pct=40)
        self.assertEqual(services.synthese("session", s)["couts"], Decimal("60000"))
        self.assertEqual(services.synthese("session", s2)["couts"], Decimal("40000"))
        with self.assertRaises(ValidationError):  # déjà rattaché
            services.rattacher(self.gestionnaire, "session", s, dossier=d, part_pct=1)

    def test_cout_de_revient_saisi_conserve(self):
        s = self.session(cout_revient=Decimal("120000"))
        syn = services.synthese("session", s)
        self.assertEqual((syn["couts"], syn["cout_source"]), (Decimal("120000"), "SAISI"))
        self.vacation(s, "2")
        self.assertEqual(services.synthese("session", s)["cout_source"], "PIECES")  # les pièces remplacent l'estimation


class RentabiliteTests(Base):
    def test_rentabilite_formation_prestation_formateur_et_cout_moyen(self):
        interne = FormateurDFIR.objects.create(user=self.chef, categorie="FORMATEUR")
        s1, s2 = self.session(formateur=interne), self.session(formateur=interne)
        self.titre_encaisse(self.devis_valide(s1, qte=2), montant="236000")
        v = Vacation.objects.create(intervenant=self.interv, periode_debut=timezone.localdate(), periode_fin=timezone.localdate(), objet="v", statut="TRANSMISE")
        LigneVacation.objects.create(vacation=v, session=s1, libelle="x", heures=Decimal("5"), tarif_horaire=Decimal("20000"))
        LigneVacation.objects.create(vacation=v, session=s2, libelle="x", heures=Decimal("3"), tarif_horaire=Decimal("20000"))
        r = services.rentabilite()
        f = r["formations"][0]
        self.assertEqual((f["produits_ht"], f["couts"], f["marge"], f["sessions"]), (Decimal("200000"), Decimal("160000"), Decimal("40000"), 2))
        self.assertEqual(r["prestations"][0]["libelle"], "Métrologie de base")
        self.assertEqual(r["cout_moyen_formation"], Decimal("80000"))  # (100 000 + 60 000) / 2
        self.assertEqual(r["formateurs"][0]["produits_ht"], Decimal("200000"))
        t = services.tableau()
        self.assertEqual((t["produits_ht"], t["couts"], t["marge"]), (Decimal("200000"), Decimal("160000"), Decimal("40000")))
        self.assertEqual({c["code"]: c["montant"] for c in t["couts_par_categorie"]}["VACATIONS"], Decimal("160000"))

    def test_api_lecture_et_filtre_annee(self):
        self.titre_encaisse(self.devis_valide(self.session()), montant="100000")
        c = self.as_(self.chef)
        self.assertEqual(c.get(API + "tableau/").data["encaisse"], Decimal("100000"))
        self.assertEqual(c.get(API + "tableau/?annee=1999").data["produits_ht"], 0)
        self.assertEqual(c.get(API + "rentabilite/").status_code, 200)
        self.assertEqual(c.get(API + "recouvrement/").status_code, 200)
        self.assertEqual(c.get(API + "references/").data["niveau"], 1)
        self.assertEqual(self.as_(self.expert).get(API + "tableau/").status_code, 403)
        self.assertEqual(self.as_(self.chef).get(API + "tableau/?annee=abc").status_code, 400)

    def test_kpis_historiques_integrent_les_encaissements(self):
        s = self.session()
        self.titre_encaisse(self.devis_valide(s), montant="236000")
        from .views import compute_financiers_kpis

        k = compute_financiers_kpis()
        self.assertEqual(k["chiffre_affaires_formations"], 236000.0)
        self.assertEqual(k["taux_recouvrement"], 100.0)
        self.assertEqual(k["rentabilite_par_programme"][0]["chiffre_affaires"], 200000.0)


class TarifTests(Base):
    def proposer(self, **kw):
        corps = {"prestation": self.presta.pk, "montant_ht": "120000", "date_effet": (timezone.localdate() + timedelta(days=15)).isoformat(), "justification": "Hausse du coût des intervenants"}
        corps.update(kw)
        return self.as_(self.gestionnaire).post(API + "tarifs/", corps, format="json")

    def test_circuit_directeur_puis_daaf_cree_le_tarif(self):
        r = self.proposer()
        self.assertEqual(r.status_code, 201, r.data)
        p = PropositionTarif.objects.get(pk=r.data["id"])
        self.assertEqual((p.statut, r.data["etape"]), ("EN_VALIDATION", "Validation du directeur DFIR"))
        self.assertEqual(self.presta.tarif_a(timezone.localdate() + timedelta(days=20)), Decimal("100000"))  # rien avant validation
        engine.decider(p.instance_validation, self.directeur, "APPROUVE")
        p.refresh_from_db()
        self.assertEqual(p.statut, "EN_VALIDATION")
        engine.decider(p.instance_validation, self.daaf, "APPROUVE")
        p.refresh_from_db()
        self.assertEqual(p.statut, "VALIDEE")
        self.assertEqual(self.presta.tarif_a(timezone.localdate() + timedelta(days=20)), Decimal("120000"))
        self.assertEqual(self.presta.tarif_a(), Decimal("100000"))  # l'ancien tarif reste en vigueur jusqu'à la date d'effet
        cat = self.as_(self.chef).get(API + "tarifs/").data["catalogue"][0]
        self.assertEqual((cat["tarif"], Decimal(str(cat["a_venir"]["montant_ht"]))), (Decimal("100000"), Decimal("120000")))

    def test_rejet_et_nouvelle_prestation(self):
        p = PropositionTarif.objects.get(pk=self.proposer().data["id"])
        engine.decider(p.instance_validation, self.directeur, "REJETE", "Trop élevé")
        p.refresh_from_db()
        self.assertEqual((p.statut, p.motif), ("REJETEE", "Trop élevé"))
        self.assertEqual(Tarif.objects.filter(prestation=self.presta).count(), 1)
        r = self.proposer(prestation=None, nouvelle_prestation="Étude de faisabilité", categorie="AUTRE", unite="étude", montant_ht="750000")
        self.assertEqual(r.status_code, 201, r.data)
        p2 = PropositionTarif.objects.get(pk=r.data["id"])
        engine.decider(p2.instance_validation, self.directeur, "APPROUVE")
        engine.decider(p2.instance_validation, self.daaf, "APPROUVE")
        nouvelle = Prestation.objects.get(libelle="Étude de faisabilité")
        self.assertEqual((nouvelle.direction, nouvelle.tarifs.get().montant_ht), (self.dfir, Decimal("750000")))

    def test_controles(self):
        self.assertEqual(self.proposer(montant_ht="0").status_code, 400)
        self.assertEqual(self.proposer(justification="  ").status_code, 400)
        self.assertEqual(self.proposer(prestation=None).status_code, 400)
        self.assertEqual(self.as_(self.chef).post(API + "tarifs/", {}, format="json").status_code, 403)
        self.assertEqual(PropositionTarif.objects.count(), 0)
