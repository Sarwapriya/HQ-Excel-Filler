"""Opens AI Provider Settings. The Excel and database screens are not built yet."""
import tkinter as tk
from tkinter import messagebox

from ai_engine.errors import ConfigurationError
from ai_engine.provider_manager import ProviderManager
from ai_engine.settings import load_settings
from security.credential_store import CredentialStore
from ui.ai_settings_window import AISettingsFrame


def main() -> None:
    root = tk.Tk()
    root.title("HQ Excel Filler - AI Provider Settings")
    try:
        settings = load_settings()
    except ConfigurationError as ex:
        messagebox.showerror("Settings", str(ex))
        return
    AISettingsFrame(root, ProviderManager(settings, CredentialStore())).pack(fill="both", expand=True)
    root.mainloop()


if __name__ == "__main__":
    main()
