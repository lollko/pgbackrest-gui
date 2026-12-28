"""Využitie disku repozitára."""
import shutil
import os

REPO_PATH = os.environ.get('PBR_REPO_PATH', '/var/lib/pgbackrest')


def disk_bytes():
    """(total, used, free) disku repozitára v bajtoch; OSError keď nie je dostupný."""
    return shutil.disk_usage(REPO_PATH)


def get_disk_usage():
    """Disk repozitára v GB a % ({error} keď nie je dostupný)."""
    try:
        total, used, free = disk_bytes()
        return {
            "total": round(total / (1024**3), 2),
            "used": round(used / (1024**3), 2),
            "free": round(free / (1024**3), 2),
            "percent": round((used / total) * 100, 1)
        }
    except OSError as e:
        return {"error": str(e)}
