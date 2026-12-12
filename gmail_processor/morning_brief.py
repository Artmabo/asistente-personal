"""
MorningBrief: resumen diario instantáneo desde archivos JSON locales.
Sin llamadas a Gmail ni a Anthropic — solo lectura de estado local.
Resultado cacheado por 1 hora para no recalcular en cada recarga; la caché
se descarta antes si cambia alguno de los archivos de origen.
"""
import json
from datetime import datetime, timedelta
from pathlib import Path

_CACHE_PATH = Path("morning_brief_cache.json")
_TTL_HOURS  = 1

# Archivos locales de los que se construye el resumen. Si alguno se modifica
# después de generar la caché (p. ej. tras una limpieza o al clasificar
# contactos), la caché deja de ser válida aunque no haya pasado la hora.
_SOURCE_FILES = (
    "contact_profiles.json",
    "analysis_state.json",
    "cleanup_summary.json",
)


class MorningBrief:

    def generate(self, service=None) -> dict:
        """
        Devuelve el resumen del día. Usa caché si tiene menos de 1 hora.
        El parámetro service se acepta por compatibilidad pero no se usa.
        """
        cached = self._load_cache()
        if cached:
            return cached
        brief = self._build()
        self._save_cache(brief)
        return brief

    def force_refresh(self) -> dict:
        """Elimina la caché y regenera el resumen inmediatamente."""
        if _CACHE_PATH.exists():
            _CACHE_PATH.unlink()
        return self.generate()

    # ── Construcción ─────────────────────────────────────────────────────────

    def _build(self) -> dict:
        today = datetime.now()
        hour  = today.hour
        if hour < 12:
            greeting = "Buenos días"
        elif hour < 19:
            greeting = "Buenas tardes"
        else:
            greeting = "Buenas noches"

        profiles_raw = self._read_json("contact_profiles.json", {})
        state        = self._read_json("analysis_state.json",   {})

        profiles      = profiles_raw.get("profiles", {})
        pending_list  = state.get("pending", [])
        pending_count = len(pending_list)
        stats         = state.get("stats", {})
        personal      = stats.get("personal", 0)
        spam          = stats.get("spam",     0)

        # Alertas de los perfiles + perfiles desactualizados
        alerts: list[str] = []
        stale_profiles: list[str] = []
        for addr, p in profiles.items():
            for al in p.get("alerts", [])[:1]:
                alerts.append(al)
            try:
                built_at = datetime.fromisoformat(p.get("built_at", ""))
                if (today - built_at).days > 7:
                    stale_profiles.append(p.get("name") or addr)
            except Exception:
                stale_profiles.append(p.get("name") or addr)
        if stale_profiles:
            n = len(stale_profiles)
            alerts.append(
                f"{n} perfil{'es' if n > 1 else ''} de contacto desactualizado{'s' if n > 1 else ''} "
                f"(más de 7 días sin actualizar). Ve a Mis Contactos → Actualizar perfiles."
            )

        # Correos nuevos de contactos importantes: leemos reviewed con fecha reciente
        new_from_important: list[dict] = []
        reviewed = state.get("reviewed", {})
        for addr, entry in reviewed.items():
            if entry.get("decision") != "personal":
                continue
            profile = profiles.get(addr, {})
            last_c  = profile.get("last_contact", "")
            if not last_c:
                continue
            try:
                d = datetime.strptime(last_c, "%Y-%m-%d")
                if (today - d).days <= 7:
                    new_from_important.append({
                        "name":  profile.get("name", addr) or addr,
                        "email": addr,
                        "date":  last_c,
                    })
            except Exception:
                continue
        # Más recientes primero: el resumen muestra solo los 5 primeros.
        new_from_important.sort(key=lambda c: c["date"], reverse=True)

        # Last cleanup run info
        last_cleanup = self._read_json("cleanup_summary.json", {})
        last_cleanup_info = None
        cleanup_recommended = False
        if last_cleanup.get("ts"):
            try:
                ts = datetime.fromisoformat(last_cleanup["ts"])
                trashed = last_cleanup.get("trashed", 0)
                dry = last_cleanup.get("dry_run", True)
                days_since = (today - ts).days
                if not dry and trashed > 0 and days_since <= 7:
                    last_cleanup_info = {
                        "ts":      last_cleanup["ts"],
                        "trashed": trashed,
                        "skipped": last_cleanup.get("skipped", 0),
                        "kept":    last_cleanup.get("kept", 0),
                    }
                if days_since > 14:
                    cleanup_recommended = True
            except Exception:
                pass
        else:
            cleanup_recommended = True

        # Texto del resumen
        parts: list[str] = []
        if personal > 0:
            parts.append(f"{personal} contacto{'s' if personal > 1 else ''} importante{'s' if personal > 1 else ''} registrado{'s' if personal > 1 else ''}")
        if pending_count > 0:
            parts.append(f"{pending_count} contacto{'s' if pending_count > 1 else ''} pendiente{'s' if pending_count > 1 else ''} de revisión")
        if alerts:
            parts.append(f"{len(alerts)} aviso{'s' if len(alerts) > 1 else ''} de tus contactos")

        summary_text = ("Hoy " + ", ".join(parts) + ".") if parts else "Todo está en orden. Tu correo está al día."

        return {
            "greeting":             greeting,
            "summary_text":         summary_text,
            "new_from_important":   new_from_important[:5],
            "pending_decisions":    pending_count,
            "alerts":               alerts[:5],
            "storage_percent":      None,
            "personal_count":       personal,
            "spam_count":           spam,
            "last_cleanup":         last_cleanup_info,
            "cleanup_recommended":  cleanup_recommended,
            "generated_at":         datetime.now().isoformat(timespec="seconds"),
        }

    # ── Caché y persistencia ──────────────────────────────────────────────────

    def _load_cache(self) -> dict | None:
        """Devuelve el resumen cacheado si sigue vigente, o None.

        La caché es vigente si tiene menos de _TTL_HOURS y ningún archivo de
        _SOURCE_FILES se ha modificado después de generarla.
        """
        if not _CACHE_PATH.exists():
            return None
        try:
            data = json.loads(_CACHE_PATH.read_text(encoding="utf-8"))
            dt   = datetime.fromisoformat(data.get("generated_at", ""))
        except Exception:
            return None
        if (datetime.now() - dt) >= timedelta(hours=_TTL_HOURS):
            return None
        if self._sources_changed_since(dt):
            return None
        return data

    @staticmethod
    def _sources_changed_since(moment: datetime) -> bool:
        """True si algún archivo de origen se modificó después de `moment`."""
        # generated_at se guarda con precisión de segundos; se compara con el
        # segundo completo siguiente para no invalidar por redondeo.
        threshold = moment.timestamp() + 1
        for name in _SOURCE_FILES:
            try:
                if Path(name).stat().st_mtime > threshold:
                    return True
            except OSError:
                continue  # archivo inexistente o inaccesible: no invalida
        return False

    def _save_cache(self, brief: dict):
        """Guarda el resumen; si falla el disco, el resumen se sirve igual."""
        try:
            _CACHE_PATH.write_text(
                json.dumps(brief, ensure_ascii=False, indent=2), encoding="utf-8"
            )
        except OSError:
            pass

    def _read_json(self, path: str, default: dict) -> dict:
        p = Path(path)
        if p.exists():
            try:
                return json.loads(p.read_text(encoding="utf-8"))
            except Exception:
                pass
        return default
