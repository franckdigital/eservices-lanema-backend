"""
Configuration Celery pour ediligence
"""
import os
from celery import Celery
from celery.schedules import crontab

# Définir le module de settings Django par défaut
os.environ.setdefault('DJANGO_SETTINGS_MODULE', 'ediligence.settings')

# Créer l'instance Celery
app = Celery('ediligence')

# Charger la configuration depuis Django settings avec le namespace CELERY
app.config_from_object('django.conf:settings', namespace='CELERY')

# Découvrir automatiquement les tâches dans les applications Django
# Celery cherche automatiquement un fichier tasks.py dans chaque app
def get_installed_apps():
    from django.conf import settings
    return settings.INSTALLED_APPS

app.autodiscover_tasks(get_installed_apps)

# Modules de tâches qui ne s'appellent pas tasks.py : l'autodiscover ne les voit pas,
# le worker rejetait donc leurs tâches ("unregistered task").
# Seul tasks_presence est enregistré volontairement : geofencing_tasks contient
# cleanup_old_locations (suppression des positions GPS > 7 jours) et ne doit pas
# être activé sans décision explicite.
app.conf.imports = ('core.tasks_presence',)

# Configuration du scheduler Beat
app.conf.beat_schedule = {
    # check_agent_exits (sorties > 1 h -> statut 'absent') n'est pas planifié :
    # les sorties ne sont pas retenues ; la tâche n'a d'ailleurs jamais tourné.
    'remind-forgotten-departures-at-14h30': {
        'task': 'core.tasks_presence.remind_forgotten_departures',
        'schedule': crontab(hour=14, minute=30),  # 14h30 (UTC = heure d'Abidjan)
    },
    'remind-forgotten-departures-at-12h30': {
        'task': 'core.tasks_presence.remind_forgotten_departures',
        'schedule': crontab(hour=12, minute=30),  # 12h30 (UTC = heure d'Abidjan)
    },
    'remind-forgotten-departures-at-16h15': {
        'task': 'core.tasks_presence.remind_forgotten_departures',
        'schedule': crontab(hour=16, minute=15),  # 16h15 (UTC = heure d'Abidjan)
    },
    'check-geofence-violations-every-5-minutes': {
        'task': 'core.geofencing_tasks.check_geofence_violations',
        'schedule': 300.0,  # 5 minutes en secondes
        'options': {'expires': 290.0}  # Expire avant la prochaine exécution
    },
    'cleanup-old-locations-daily': {
        'task': 'core.geofencing_tasks.cleanup_old_locations',
        'schedule': crontab(hour=2, minute=0),  # Tous les jours à 2h00
    },
    'cleanup-old-alerts-weekly': {
        'task': 'core.geofencing_tasks.cleanup_old_alerts',
        'schedule': crontab(hour=3, minute=0, day_of_week=1),  # Tous les lundis à 3h00
    },
    'generate-geofence-report-daily': {
        'task': 'core.geofencing_tasks.generate_geofence_report',
        'schedule': crontab(hour=18, minute=0),  # Tous les jours à 18h00
    },
    'sync-dfir-email-every-5-minutes': {
        'task': 'dfir_email.tasks.sync_tous_comptes_email_dfir',
        'schedule': 300.0,  # 5 minutes en secondes
        'options': {'expires': 290.0}
    },
}

# Fermeture automatique de 17h : seulement si FERMETURE_AUTO_DEPARTS_ACTIVE (settings),
# suspendue à la demande de la direction.
def _fermeture_auto_active():
    from django.conf import settings
    return getattr(settings, 'FERMETURE_AUTO_DEPARTS_ACTIVE', False)


try:
    if _fermeture_auto_active():
        app.conf.beat_schedule['auto-close-forgotten-departures-at-17h'] = {
            'task': 'core.tasks_presence.auto_close_forgotten_departures',
            'schedule': crontab(hour=17, minute=0),
        }
except Exception:
    pass

# Configuration du timezone
app.conf.timezone = 'UTC'

@app.task(bind=True, ignore_result=True)
def debug_task(self):
    print(f'Request: {self.request!r}')
