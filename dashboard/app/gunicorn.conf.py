"""Nastavenia gunicornu nad rámec ExecStart (načíta ich sám z WorkingDirectory)."""
# riadiaci socket (gunicorn od 25.1 ho otvára v ~/.gunicorn) nepoužívame
control_socket_disable = True
