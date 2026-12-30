"""
Rappels de pointage du départ — déclenchement manuel par un administrateur
(page Paramètres). Les rappels automatiques sont planifiés à 12h30, 14h30 et
16h15 par Celery Beat (core.tasks_presence.remind_forgotten_departures).
"""
from rest_framework import status
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from .tasks_presence import (
    presences_sans_depart, envoyer_rappels_depart, utilisateur_presence, identite_presence,
)

HORAIRES_RAPPELS = ['12:30', '14:30', '16:15']
HEURE_FERMETURE_AUTO = '17:00'


def _fermeture_auto_active():
    from django.conf import settings
    return getattr(settings, 'FERMETURE_AUTO_DEPARTS_ACTIVE', False)


def _est_admin(user):
    profile = getattr(user, 'profile', None)
    return bool(user.is_superuser or (profile and profile.role == 'ADMIN'))


class RappelDepartView(APIView):
    """
    GET  : agents qui ont pointé leur arrivée aujourd'hui sans pointer leur départ.
    POST : leur envoie immédiatement le rappel (notification + push).
    Réservé aux administrateurs.
    """
    permission_classes = [IsAuthenticated]

    def _refuser(self):
        return Response({'error': 'Action réservée aux administrateurs.'}, status=status.HTTP_403_FORBIDDEN)

    def get(self, request):
        if not _est_admin(request.user):
            return self._refuser()
        agents = []
        for p in presences_sans_depart().order_by('heure_arrivee'):
            nom, matricule = identite_presence(p)
            agents.append({
                'presence_id': p.id,
                'nom': nom,
                'matricule': matricule,
                'heure_arrivee': p.heure_arrivee.strftime('%H:%M') if p.heure_arrivee else None,
                # Sans compte (fiche agent seule), l'agent ne peut pas recevoir de rappel
                'a_un_compte': bool(utilisateur_presence(p)),
            })
        return Response({
            'agents': agents,
            'total': len(agents),
            'horaires_rappels': HORAIRES_RAPPELS,
            'heure_fermeture_auto': HEURE_FERMETURE_AUTO,
            'fermeture_auto_active': _fermeture_auto_active(),
        })

    def post(self, request):
        if not _est_admin(request.user):
            return self._refuser()
        envoyes = envoyer_rappels_depart()
        return Response({
            'envoyes': envoyes,
            'message': f"Rappel envoyé à {envoyes} agent(s)." if envoyes
                       else "Aucun agent à relancer : tous ont pointé leur départ ou personne n'a pointé d'arrivée.",
        })
