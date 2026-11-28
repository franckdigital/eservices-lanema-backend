"""Journal d'audit généralisé : fonction `journaliser` et mixin de ViewSet."""
import json

from .models import JournalOperation


def _ip(request):
    if request is None:
        return None
    xff = request.META.get("HTTP_X_FORWARDED_FOR")
    ip = xff.split(",")[0].strip() if xff else request.META.get("REMOTE_ADDR")
    return ip or None


def _json_safe(data):
    try:
        return json.loads(json.dumps(data, default=str))
    except (TypeError, ValueError):
        return {}


def journaliser(request, action, instance=None, *, modele=None, objet_id=None, objet_repr=None, changements=None, user=None):
    """Enregistre une opération. Ne lève jamais d'exception (un échec d'audit
    ne doit pas bloquer l'opération métier)."""
    try:
        acteur = user or (getattr(request, "user", None) if request is not None else None)
        if acteur is not None and not getattr(acteur, "is_authenticated", False):
            acteur = None
        if instance is not None:
            modele = modele or instance._meta.label
            objet_id = objet_id if objet_id is not None else instance.pk
            objet_repr = objet_repr or str(instance)
        return JournalOperation.objects.create(
            acteur=acteur,
            acteur_nom=(acteur.get_full_name() or acteur.username) if acteur else "",
            action=action,
            modele=modele or "",
            objet_id=str(objet_id or ""),
            objet_repr=(objet_repr or "")[:255],
            changements=_json_safe(changements or {}),
            ip=_ip(request),
        )
    except Exception:  # pragma: no cover
        return None


class AuditMixin:
    """Mixin pour ModelViewSet : journalise création, modification, suppression."""

    def _snapshot(self, instance):
        try:
            return _json_safe(self.get_serializer(instance).data)
        except Exception:  # pragma: no cover
            return {}

    def perform_create(self, serializer):
        super().perform_create(serializer)
        journaliser(self.request, "CREATE", serializer.instance, changements={"apres": self._snapshot(serializer.instance)})

    def perform_update(self, serializer):
        avant = self._snapshot(serializer.instance)
        super().perform_update(serializer)
        apres = self._snapshot(serializer.instance)
        diff = {k: {"avant": avant.get(k), "apres": v} for k, v in apres.items() if avant.get(k) != v}
        journaliser(self.request, "UPDATE", serializer.instance, changements=diff)

    def perform_destroy(self, instance):
        snap = self._snapshot(instance)
        repr_, modele, pk = str(instance), instance._meta.label, instance.pk
        super().perform_destroy(instance)
        journaliser(self.request, "DELETE", None, modele=modele, objet_id=pk, objet_repr=repr_, changements={"avant": snap})
