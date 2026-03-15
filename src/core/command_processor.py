#src/core/command_processor.py
import configparser
import os

from src.constants import COMMAND_FILE
from src.utils.logger import logger


class CommandProcessor:
    def get_base_config(self):
        config = configparser.ConfigParser()

        defaults = {
            "SYMBOL": "A01603",
            "QUANTITY": 1,
            "TARGET_PROFIT_KRW": 50000,
            "STOP_LOSS_KRW": 200000,
            "COMMAND_ID": "WEB_DEFAULT",
        }

        if not os.path.exists(COMMAND_FILE):
            logger.warning(
                "[CMD] COMMAND_FILE not found: %s, using hardcoded default",
                COMMAND_FILE,
            )
            return defaults

        try:
            config.read(COMMAND_FILE, encoding="utf-8")

            logger.info("[CMD] sections: %s", config.sections())
            logger.info(
                "[CMD] ORDER.SYMBOL   = %s",
                config.get("ORDER", "SYMBOL", fallback="?"),
            )
            logger.info(
                "[CMD] ORDER.QUANTITY = %s",
                config.get("ORDER", "QUANTITY", fallback="?"),
            )

            cfg = {
                "SYMBOL": config.get("ORDER", "SYMBOL", fallback=defaults["SYMBOL"]),
                "QUANTITY": config.getint("ORDER", "QUANTITY", fallback=defaults["QUANTITY"]),
                "TARGET_PROFIT_KRW": config.getint(
                    "ORDER",
                    "TARGET_PROFIT_KRW",
                    fallback=defaults["TARGET_PROFIT_KRW"],
                ),
                "STOP_LOSS_KRW": config.getint(
                    "ORDER",
                    "STOP_LOSS_KRW",
                    fallback=defaults["STOP_LOSS_KRW"],
                ),
                "COMMAND_ID": defaults["COMMAND_ID"],
            }

            logger.info("[CMD] loaded base config: %s", cfg)
            return cfg

        except Exception as e:
            logger.error("[CMD] error reading %s: %s, using fallback default", COMMAND_FILE, e)
            return defaults