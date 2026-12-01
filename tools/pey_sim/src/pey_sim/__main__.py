import logging
import os

from pey_sim.server import Config, serve

logging.basicConfig(level=logging.INFO, format="%(message)s")
logging.getLogger("httpx").setLevel(logging.WARNING)  # its INFO line is not JSON
port = int(os.environ.get("PEY_SIM_PORT", "8090"))
server = serve(Config.from_env(), port=port)
logging.getLogger("pey_sim").info(
    '{"message": "Pey simulator (test double) listening", "event": "sim.started", "port": %d}', port
)
server.serve_forever()
