"""AI Provider Settings screen (Tkinter). Stored tokens are never read back into it."""
import queue
import threading
import tkinter as tk
from tkinter import messagebox, ttk

from keyring.errors import KeyringError

from ai_engine.errors import AIProviderError, ConfigurationError
from ai_engine.provider_manager import PROVIDERS, ProviderManager
from ai_engine.settings import ProviderConfig, save_settings
from security.credential_store import CredentialError, clean_secret

FIELDS = (
    ("display_name", "AI Provider Name"),
    ("base_url", "API Base URL"),
    ("endpoint", "API Endpoint"),
    ("model", "Model Name"),
    ("auth_type", "Authentication Type"),
    ("timeout", "Request Timeout (s)"),
)
EXPECTED = (AIProviderError, CredentialError, KeyringError, OSError)


class AISettingsFrame(ttk.Frame):
    def __init__(self, parent, manager: ProviderManager, settings_path=None):
        super().__init__(parent, padding=16)
        self.manager = manager
        self.path = settings_path
        self.provider = tk.StringVar(value=manager.settings.active)
        self.active = tk.BooleanVar()
        self.vars = {name: tk.StringVar() for name, _ in FIELDS}
        self.results: queue.Queue = queue.Queue()
        self.columnconfigure(1, weight=1)

        ttk.Label(self, text="Provider").grid(row=0, column=0, sticky="w", pady=4)
        picker = ttk.Frame(self)
        picker.grid(row=0, column=1, columnspan=2, sticky="w")
        self.controls = []
        for name in PROVIDERS:
            button = ttk.Radiobutton(picker, text="Knox / FabriX" if name == "knox" else "OpenAI",
                                     value=name, variable=self.provider, command=self.show)
            button.pack(side="left", padx=(0, 12))
            self.controls.append(button)

        for row, (name, label) in enumerate(FIELDS, 1):
            ttk.Label(self, text=label).grid(row=row, column=0, sticky="w", pady=4, padx=(0, 12))
            state = "readonly" if name == "auth_type" else "normal"
            ttk.Entry(self, textvariable=self.vars[name], width=60, state=state).grid(
                row=row, column=1, columnspan=2, sticky="ew")
        ttk.Label(self, text="Additional Headers\n(Name: value, not secret)").grid(
            row=7, column=0, sticky="nw", pady=4)
        self.headers = tk.Text(self, height=3, width=60)
        self.headers.grid(row=7, column=1, columnspan=2, sticky="ew", pady=4)

        self.secrets_frame = ttk.LabelFrame(self, text="Credentials (Windows Credential Manager)", padding=8)
        self.secrets_frame.grid(row=8, column=0, columnspan=3, sticky="ew", pady=8)
        self.secrets_frame.columnconfigure(1, weight=1)
        self.secret_vars: dict[str, tk.StringVar] = {}

        ttk.Checkbutton(self, text="Use this provider for AI mapping", variable=self.active).grid(
            row=9, column=0, columnspan=3, sticky="w")
        buttons = ttk.Frame(self)
        buttons.grid(row=10, column=0, columnspan=3, sticky="w", pady=8)
        for text, command in (("Save Configuration", self.save),
                              ("Test API Connection", lambda: self.check("test_connection")),
                              ("Validate Authentication", lambda: self.check("authenticate"))):
            button = ttk.Button(buttons, text=text, command=command)
            button.pack(side="left", padx=(0, 8))
            self.controls.append(button)
        self.status = ttk.Label(self, wraplength=620)
        self.status.grid(row=11, column=0, columnspan=3, sticky="w")
        self.show()

    def set_status(self, message: str, ok: bool | None = None) -> None:
        color = {True: "#137333", False: "#b3261e", None: "#444444"}[ok]
        self.status.configure(text=message, foreground=color)

    def show(self) -> None:
        """Load the selected provider's saved settings into the form."""
        name = self.provider.get()
        config = self.manager.settings.providers[name]
        for field, _ in FIELDS:
            value = getattr(config, field)
            self.vars[field].set(f"{value:g}" if field == "timeout" else value)
        self.headers.delete("1.0", "end")
        self.headers.insert("1.0", "\n".join(f"{k}: {v}" for k, v in config.extra_headers.items()))
        self.active.set(self.manager.settings.active == name)
        self.show_credentials()
        self.set_status("Not tested")

    def show_credentials(self) -> None:
        for child in self.secrets_frame.winfo_children():
            child.destroy()
        self.secret_vars = {}
        name = self.provider.get()
        for row, f in enumerate(PROVIDERS[name].credential_fields):
            var = self.secret_vars[f.name] = tk.StringVar()
            try:
                saved = self.manager.store.exists(name, f.name)
            except KeyringError:
                saved = False
            ttk.Label(self.secrets_frame, text=f.label).grid(row=row, column=0, sticky="w", padx=(0, 12))
            ttk.Entry(self.secrets_frame, textvariable=var, show="•").grid(row=row, column=1, sticky="ew", pady=3)
            ttk.Label(self.secrets_frame, text="Saved; type to replace" if saved else "Not set").grid(
                row=row, column=2, padx=8)
            ttk.Button(self.secrets_frame, text="Delete", state="normal" if saved else "disabled",
                       command=lambda n=f.name, label=f.label: self.delete(n, label)).grid(row=row, column=3)

    def read_form(self) -> tuple[ProviderConfig, dict[str, str]]:
        values = {name: var.get().strip() for name, var in self.vars.items()}
        try:
            values["timeout"] = float(values["timeout"])
        except ValueError:
            raise ConfigurationError("Request Timeout must be a number.") from None
        headers = {}
        for line in self.headers.get("1.0", "end").splitlines():
            if line.strip():
                key, colon, value = line.partition(":")
                if not colon:
                    raise ConfigurationError("Write each additional header as 'Name: value'.")
                headers[key.strip()] = value.strip()
        config = ProviderConfig(**values, extra_headers=headers)
        config.validate(require_url=False)
        secrets = {n: clean_secret(v.get()) for n, v in self.secret_vars.items() if v.get().strip()}
        return config, secrets

    def save(self) -> None:
        name, settings = self.provider.get(), self.manager.settings
        try:
            config, secrets = self.read_form()
            for field, value in secrets.items():
                self.manager.store.set(name, field, value)
            settings.providers[name] = config
            if self.active.get():
                settings.active = name
            elif settings.active == name:
                self.active.set(True)  # one provider is always active
            save_settings(settings, self.path)
        except EXPECTED as ex:
            self.set_status(f"Not saved. {ex}", False)
            return
        self.show_credentials()
        self.set_status("Configuration saved.", True)

    def delete(self, field: str, label: str) -> None:
        if not messagebox.askyesno("Delete credential", f"Delete the stored {label}?", parent=self):
            return
        try:
            self.manager.store.delete(self.provider.get(), field)
        except EXPECTED as ex:
            self.set_status(f"Not deleted. {ex}", False)
            return
        self.show_credentials()
        self.set_status(f"{label} deleted.")

    def check(self, method: str) -> None:
        """Run a provider check on the values in the form, off the UI thread."""
        try:
            config, secrets = self.read_form()
            provider = self.manager.get(self.provider.get(), config, secrets)
        except EXPECTED as ex:
            self.set_status(str(ex), False)
            return

        def work():
            try:
                status = getattr(provider, method)()
                self.results.put((status.message, status.ok))
            except EXPECTED as ex:
                self.results.put((str(ex), False))
            except Exception as ex:  # keep details out of the UI: they could hold request data
                self.results.put((f"Unexpected error: {type(ex).__name__}", False))

        self._enable(False)
        self.set_status("Checking…")
        threading.Thread(target=work, daemon=True).start()
        self.after(100, self._poll)

    def _poll(self) -> None:
        try:
            message, ok = self.results.get_nowait()
        except queue.Empty:
            self.after(100, self._poll)
            return
        self._enable(True)
        self.set_status(message, ok)

    def _enable(self, enabled: bool) -> None:
        for control in self.controls:
            control.configure(state="normal" if enabled else "disabled")
