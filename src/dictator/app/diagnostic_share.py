"""Attach a support ZIP to the Windows share sheet belonging to the current window."""
import asyncio

from ..core.diagnostics import export_diagnostics


async def prepare(harness):
    from winrt.windows.storage import StorageFile

    target = harness.paths.cache / "support" / "dictator-diagnostics.zip"
    await asyncio.to_thread(export_diagnostics, harness, target)
    return await StorageFile.get_file_from_path_async(str(target.resolve()))


class DiagnosticShare:
    def __init__(self, owner):
        self.owner = owner
        self.manager = self.token = None
        owner.destroyed.connect(self.clear)

    def clear(self):
        if self.manager is not None and self.token is not None:
            self.manager.remove_data_requested(self.token)
        self.manager = self.token = None

    def show(self, file, title):
        from winrt.windows.applicationmodel.datatransfer.interop import get_for_window, show_share_ui_for_window

        self.clear()
        hwnd = int(self.owner.window().winId())
        self.manager = get_for_window(hwnd)

        def requested(_, event):
            package = event.request.data
            package.properties.title = title
            package.set_storage_items([file], True)

        self.token = self.manager.add_data_requested(requested)
        try:
            show_share_ui_for_window(hwnd)
        except OSError:
            self.clear()
            raise
