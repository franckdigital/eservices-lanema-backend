"""Accès du personnel du pôle financier à la facturation du laboratoire (espace finance DAAF)."""
from django.contrib.auth.models import User
from django.test import TestCase
from rest_framework.test import APIClient

from clients.models import ClientProfile, LaboRolePermission
from clients.permissions_catalog import user_has_permission
from core.models import Direction, UserProfile


def compte(username, role, direction):
    u = User.objects.create_user(username, f"{username}@test.ci", "x")
    UserProfile.objects.update_or_create(user=u, defaults={"role": role, "direction": direction})
    u.refresh_from_db()
    return u


class AccesFacturationLaboTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.sf = Direction.objects.create(nom="DAAF — Service financier")
        cls.ac = Direction.objects.create(nom="Agence comptable")
        cls.deal = Direction.objects.create(nom="Direction des Essais et Analyses de Laboratoire")
        cls.autre = Direction.objects.create(nom="Autre direction")

    def moi(self, u):
        c = APIClient()
        c.force_authenticate(u)
        return c.get("/api/auth/me/").data

    def test_personnel_financier_recoit_le_role_comptable(self):
        for direction, role, nom in ((self.sf, "AGENT", "agent_sf"), (self.sf, "CHEF_SERVICE", "resp_sf"), (self.ac, "AGENT", "agent_ac")):
            d = self.moi(compte(nom, role, direction))
            self.assertEqual(d["other_access"]["role"], "COMPTABLE", nom)
            self.assertEqual(ClientProfile.objects.get(user__username=nom).role, "COMPTABLE")

    def test_comportement_inchange_pour_la_dea_et_les_autres_directions(self):
        self.assertEqual(self.moi(compte("directeur_dea", "DIRECTEUR", self.deal))["other_access"]["role"], "ADMIN")
        self.assertEqual(self.moi(compte("agent_dea", "AGENT", self.deal))["other_access"]["role"], "GESTIONNAIRE")
        self.assertIsNone(self.moi(compte("agent_autre", "AGENT", self.autre))["other_access"])
        self.assertEqual(self.moi(compte("admin", "ADMIN", self.autre))["other_access"]["role"], "ADMIN")

    def test_un_profil_laboratoire_existant_n_est_pas_modifie(self):
        u = compte("compta_labo", "AGENT", self.sf)
        ClientProfile.objects.create(user=u, role="TECHNICIEN")
        self.assertEqual(self.moi(u)["other_access"]["role"], "TECHNICIEN")

    def test_le_comptable_administre_proformas_et_bons_de_commande(self):
        u = compte("agent_sf", "AGENT", self.sf)
        self.moi(u)
        u.refresh_from_db()
        for code in ("admin.proformas", "admin.bons_commande", "facturation.view", "facturation.manage", "facturation.encaisser"):
            self.assertTrue(user_has_permission(u, code), code)
        self.assertFalse(user_has_permission(u, "facturation.valider_responsable"))  # la signature du responsable reste au laboratoire
        self.assertFalse(user_has_permission(u, "essais.manage"))  # et le comptable ne gère pas les essais
        tech = User.objects.create_user("tech", password="x")
        ClientProfile.objects.create(user=tech, role="TECHNICIEN")
        for code in ("facturation.view", "admin.proformas", "admin.bons_commande"):
            self.assertFalse(user_has_permission(tech, code), code)  # le personnel technique n'a aucun accès à la facturation

    def test_gestionnaire_garde_la_signature_du_responsable(self):
        g = User.objects.create_user("gest", password="x")
        ClientProfile.objects.create(user=g, role="GESTIONNAIRE")
        self.assertTrue(user_has_permission(g, "facturation.valider_responsable"))
        self.assertTrue(LaboRolePermission.objects.filter(role="COMPTABLE", permission_code="admin.proformas", is_granted=True).exists())


class CompteLaboSeulTests(TestCase):
    """Un compte créé pour le laboratoire (ex. caisse) n'a que le profil e-diligence vide créé automatiquement :
    il est servi comme compte labo, donc limité aux écrans de son rôle (pas de pages e-diligence)."""

    def moi(self, u):
        c = APIClient()
        c.force_authenticate(u)
        return c.get("/api/auth/me/").data

    def test_compte_caisse_cree_pour_le_labo(self):
        u = User.objects.create_user("caisse", "caisse@test.ci", "x")  # profil e-diligence AGENT créé par le signal
        ClientProfile.objects.create(user=u, role="COMPTABLE")
        d = self.moi(u)
        self.assertEqual((d["account_type"], d["role"]), ("labo", "COMPTABLE"))

    def test_agent_e_diligence_avec_acces_labo_garde_son_portail(self):
        daaf = Direction.objects.create(nom="Direction Administrative et Financière - DAAF")
        u = compte("agent_daaf", "AGENT", daaf)
        ClientProfile.objects.create(user=u, role="COMPTABLE")
        d = self.moi(u)
        self.assertEqual((d["account_type"], d["other_access"]["role"]), ("ediligence", "COMPTABLE"))
        chef = User.objects.create_user("chef", "chef@test.ci", "x")
        UserProfile.objects.filter(user=chef).update(role="CHEF_SERVICE")
        ClientProfile.objects.create(user=chef, role="GESTIONNAIRE")
        self.assertEqual(self.moi(User.objects.get(pk=chef.pk))["account_type"], "ediligence")


class DroitsFacturationTests(TestCase):
    """Rôle Facturation (COMPTABLE) limité à la facturation, et matrice des droits du laboratoire éditable par
    l'administrateur e-diligence (Paramètres > Droits & Permissions > Facturation)."""

    def test_role_facturation_limite_aux_ecrans_de_facturation(self):
        u = User.objects.create_user("caisse_labo", password="x")
        ClientProfile.objects.create(user=u, role="COMPTABLE")
        for code in ("facturation.view", "facturation.encaisser", "admin.proformas", "admin.bons_commande", "notifications.view"):
            self.assertTrue(user_has_permission(u, code), code)
        for code in ("dashboard.view", "clients.view", "reporting.view", "echantillons.view", "essais.view"):
            self.assertFalse(user_has_permission(u, code), code)

    def test_admin_e_diligence_gere_la_matrice_du_laboratoire(self):
        admin = User.objects.create_user("admin_edil", password="x")
        UserProfile.objects.filter(user=admin).update(role="ADMIN")
        admin = User.objects.get(pk=admin.pk)
        c = APIClient()
        c.force_authenticate(admin)
        self.assertEqual(c.get("/api/labo/clients/admin/role-permissions/").status_code, 200)
        r = c.post("/api/labo/clients/admin/toggle-role-permission/", {"role": "COMPTABLE", "permission_code": "reporting.view"})
        self.assertEqual(r.status_code, 200)
        self.assertTrue(r.data["is_granted"])

        agent = User.objects.create_user("agent_edil", password="x")
        c.force_authenticate(User.objects.get(pk=agent.pk))
        self.assertEqual(c.get("/api/labo/clients/admin/role-permissions/").status_code, 403)

    def test_role_e_diligence_facturation_sert_le_compte_labo_facturation(self):
        """Rôle personnalisé « Facturation » choisi dans /admin/users : compte labo COMPTABLE, pas agent e-diligence."""
        u = User.objects.create_user("ange_facturation", password="x")
        ClientProfile.objects.create(user=u, role="ADMIN")  # ancien rôle labo, remplacé
        UserProfile.objects.filter(user=u).update(role="FACTURATION", direction=Direction.objects.create(nom="DAAF"))
        c = APIClient()
        c.force_authenticate(User.objects.get(pk=u.pk))
        d = c.get("/api/auth/me/").data
        self.assertEqual(d["account_type"], "labo")
        self.assertEqual(d["role"], "COMPTABLE")
        self.assertEqual(ClientProfile.objects.get(user=u).role, "COMPTABLE")

        sans_profil_labo = User.objects.create_user("facturation_neuf", password="x")
        UserProfile.objects.filter(user=sans_profil_labo).update(role="FACTURATION")
        c.force_authenticate(User.objects.get(pk=sans_profil_labo.pk))
        self.assertEqual(c.get("/api/auth/me/").data["role"], "COMPTABLE")
