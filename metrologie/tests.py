from datetime import date

from django.contrib.auth.models import User
from django.test import TestCase
from rest_framework.test import APIClient

from clients.models import ClientProfile

from .models import Equipement

API = "/api/labo/metrologie/"


def staff(username, role):
    u = User.objects.create_user(username, f"{username}@test.ci", "x")
    ClientProfile.objects.create(user=u, role=role)
    return u


class EquipementsEtEtalonnagesTests(TestCase):
    def setUp(self):
        self.admin, self.tech = staff("admin", "ADMIN"), staff("tech", "TECHNICIEN")
        self.c = APIClient()
        self.c.force_authenticate(self.admin)
        self.eq = Equipement.objects.create(code="PHM-LEE-01", designation="pH-mètre de paillasse", type="AUTRE")

    def test_les_dates_de_l_equipement_suivent_le_dernier_etalonnage(self):
        r = self.c.post(API + "etalonnages/", {"equipement": self.eq.pk, "date_etalonnage": "2025-12-01", "date_prochain": "2026-12-01", "prestataire": "DMCT"}, format="json")
        self.assertEqual((r.status_code, r.data["equipement_code"]), (201, "PHM-LEE-01"))
        e2 = self.c.post(API + "etalonnages/", {"equipement": self.eq.pk, "date_etalonnage": "2026-12-22", "date_prochain": "2027-12-22"}, format="json").data["id"]
        self.eq.refresh_from_db()
        self.assertEqual((self.eq.date_dernier_etalonnage, self.eq.date_prochain_etalonnage), (date(2026, 12, 22), date(2027, 12, 22)))
        self.assertEqual(self.c.patch(f"{API}etalonnages/{e2}/", {"date_prochain": "2027-06-22"}, format="json").status_code, 200)
        self.eq.refresh_from_db()
        self.assertEqual(self.eq.date_prochain_etalonnage, date(2027, 6, 22))
        self.assertEqual(self.c.delete(f"{API}etalonnages/{e2}/").status_code, 204)
        self.eq.refresh_from_db()
        self.assertEqual(self.eq.date_prochain_etalonnage, date(2026, 12, 1))  # retour au précédent

    def test_suppression_reservee_et_tracabilite(self):
        t = APIClient()
        t.force_authenticate(self.tech)
        self.assertEqual(t.delete(f"{API}equipements/{self.eq.pk}/").status_code, 403)
        self.assertEqual(self.c.patch(f"{API}equipements/{self.eq.pk}/", {"marque": "Marque X"}, format="json").status_code, 200)
        self.assertEqual(self.c.delete(f"{API}equipements/{self.eq.pk}/").status_code, 204)
