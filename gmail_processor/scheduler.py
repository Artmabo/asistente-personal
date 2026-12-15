"""
CleanupScheduler: limpieza automática de Gmail con APScheduler BackgroundScheduler.

Configuración persistente en cleanup_schedule.json. El scheduler corre en un
hilo de fondo mientras la aplicación Streamlit está abierta; se reinicia
automáticamente al recargar la página si enabled=true.
"""
import json
import logging
from datetime import datetime
from pathlib import Path

logger = logging.getLogger("gmail_processor.scheduler")

_CONFIG_PATH = Path("cleanup_schedule.json")

_DAYS_ES = {
    "monday":    "lunes",
    "tuesday":   "martes",
    "wednesday": "miércoles",
    "thursday":  "jueves",
    "friday":    "viernes",
    "saturday":  "sábado",
    "sunday":    "domingo",
}


def _empty_config() -> dict:
    return {
        "enabled":         False,
        "frequency":       "weekly",
        "day_of_week":     "sunday",
        "hour":            3,
        "categories":      ["spam", "promociones"],
        "last_run":        None,
        "last_run_result": None,
        "next_run":        None,
    }


try:
    from apscheduler.schedulers.background import BackgroundScheduler
    from apscheduler.triggers.cron import CronTrigger
    _APSCHEDULER_OK = True
except ImportError:
    _APSCHEDULER_OK = False


class CleanupScheduler:
    """
    Encapsula un BackgroundScheduler de APScheduler con configuración persistente.
    Usar como singleton (via st.cache_resource en app.py) para evitar múltiples instancias.
    """

    def __init__(self, config_path: str | Path = _CONFIG_PATH):
        self.config_path = Path(config_path)
        self.config      = self._load()
        self._scheduler  = None
        self._job        = None

        if _APSCHEDULER_OK:
            self._scheduler = BackgroundScheduler(daemon=True)

    # ── API pública ───────────────────────────────────────────────────────────

    @property
    def available(self) -> bool:
        return _APSCHEDULER_OK

    def configure(
        self,
        frequency:   str,
        categories:  list[str],
        hour:        int,
        day_of_week: str = "sunday",
        enabled:     bool = True,
    ) -> None:
        """Guarda configuración y reprograma si el scheduler está corriendo."""
        self.config.update({
            "frequency":   frequency,
            "categories":  categories,
            "hour":        hour,
            "day_of_week": day_of_week,
            "enabled":     enabled,
        })
        self._save()

        if enabled and self._scheduler and self._scheduler.running:
            self._reschedule()

    def start(self) -> bool:
        """Inicia el scheduler y programa la limpieza. Devuelve True si OK."""
        if not _APSCHEDULER_OK or self._scheduler is None:
            return False
        try:
            if not self._scheduler.running:
                self._scheduler.start()
            self._reschedule()
            self.config["enabled"] = True
            self._save()
            logger.info("Scheduler iniciado")
            return True
        except Exception as exc:
            logger.error(f"Error al iniciar scheduler: {exc}")
            return False

    def stop(self) -> None:
        """Pausa la limpieza programada sin borrar la configuración."""
        if self._job:
            try:
                self._job.remove()
            except Exception:
                pass
            self._job = None
        self.config["enabled"]  = False
        self.config["next_run"] = None
        self._save()
        logger.info("Scheduler detenido")

    def get_status(self) -> dict:
        """Devuelve config actualizada + next_run del job activo."""
        next_run = None
        if self._job:
            try:
                nrt = self._job.next_run_time
                next_run = nrt.isoformat() if nrt else None
            except Exception:
                pass
        return {**self.config, "next_run": next_run, "scheduler_available": _APSCHEDULER_OK}

    # ── Ejecución de limpieza ─────────────────────────────────────────────────

    def _run_cleanup(self) -> None:
        """Ejecuta la limpieza programada con todas las protecciones activas."""
        logger.info("Limpieza automática iniciada")
        try:
            from .auth import get_service
            from .actions import GmailActions
            from .cleanup_storage import StorageCleaner
            from .learning_engine import LearningEngine
            from .audit_log import AuditLogger

            service = get_service()
            actions = GmailActions(service, dry_run=False)
            engine  = LearningEngine()
            audit   = AuditLogger()
            cleaner = StorageCleaner(service, actions, engine=engine, audit=audit)
            result  = cleaner.run()
        except Exception as exc:
            result = {"error": str(exc)}
            logger.error(f"Error en limpieza automática: {exc}")

        self.config["last_run"]        = datetime.now().isoformat(timespec="seconds")
        self.config["last_run_result"] = result
        self._update_next_run()
        self._save()
        logger.info(f"Limpieza automática completada: {result}")

    # ── Internos ──────────────────────────────────────────────────────────────

    def _reschedule(self) -> None:
        if not self._scheduler:
            return
        if self._job:
            try:
                self._job.remove()
            except Exception:
                pass

        freq = self.config.get("frequency", "weekly")
        hour = int(self.config.get("hour", 3))
        dow  = self.config.get("day_of_week", "sunday")

        if freq == "daily":
            trigger = CronTrigger(hour=hour)
        elif freq == "weekly":
            trigger = CronTrigger(day_of_week=dow, hour=hour)
        else:   # monthly
            trigger = CronTrigger(day=1, hour=hour)

        self._job = self._scheduler.add_job(self._run_cleanup, trigger, misfire_grace_time=3600)
        self._update_next_run()
        self._save()

    def _update_next_run(self) -> None:
        if self._job:
            try:
                nrt = self._job.next_run_time
                self.config["next_run"] = nrt.isoformat() if nrt else None
            except Exception:
                self.config["next_run"] = None
        else:
            self.config["next_run"] = None

    def _load(self) -> dict:
        if self.config_path.exists():
            try:
                return json.loads(self.config_path.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError):
                pass
        return _empty_config()

    def _save(self) -> None:
        self.config_path.write_text(
            json.dumps(self.config, ensure_ascii=False, indent=2), encoding="utf-8"
        )


def format_next_run(iso: str | None, now: datetime | None = None) -> str:
    """Convierte un timestamp ISO de la próxima ejecución a texto legible en español.

    "hoy" / "mañana" / día de la semana se calculan por **día de calendario**,
    no por horas transcurridas: a las 23:00, una ejecución a las 03:00 es
    "mañana", y el lunes a las 10:00 una ejecución el miércoles a las 03:00 es
    "el miércoles" (no "mañana").

    APScheduler guarda ``next_run_time`` con zona horaria; se compara contra
    la hora actual en esa misma zona para no restar fechas naive y aware
    (lo que lanzaba TypeError y mostraba el ISO crudo).

    Args:
        iso: timestamp ISO 8601, con o sin zona horaria.
        now: hora actual (para pruebas); por defecto ``datetime.now()`` en la
             zona horaria de ``iso``.
    """
    if not iso:
        return "No programada"
    try:
        dt = datetime.fromisoformat(iso)
        if now is None:
            now = datetime.now(dt.tzinfo)
        elif dt.tzinfo is not None and now.tzinfo is not None:
            now = now.astimezone(dt.tzinfo)
        elif (dt.tzinfo is None) != (now.tzinfo is None):
            # Mezcla naive/aware: compara en hora local sin zona.
            dt  = dt.astimezone().replace(tzinfo=None) if dt.tzinfo else dt
            now = now.astimezone().replace(tzinfo=None) if now.tzinfo else now

        hora = dt.strftime("%H:%M")
        seconds = (dt - now).total_seconds()
        if seconds < 0:
            return f"atrasada — {dt.strftime('%d/%m/%Y a las %H:%M')}"
        if seconds < 3600:
            return f"en {max(1, int(seconds // 60))} minutos"

        days_ahead = (dt.date() - now.date()).days
        if days_ahead == 0:
            return f"hoy a las {hora}"
        if days_ahead == 1:
            return f"mañana a las {hora}"
        if days_ahead < 7:
            dia = _DAYS_ES.get(dt.strftime("%A").lower(), dt.strftime("%A"))
            return f"el {dia} a las {hora}"
        return dt.strftime("%d/%m/%Y a las %H:%M")
    except (TypeError, ValueError, OverflowError):
        return iso[:16].replace("T", " ")
