import os

# src.config is loaded at import time. Keep local deployment settings out of tests.
os.environ["PYTHON_DOTENV_DISABLED"] = "1"
os.environ["BOT_TOKEN"] = "test-bot-token"
