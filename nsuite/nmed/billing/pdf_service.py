import logging
import os
import sys
from contextlib import ExitStack
from pathlib import Path

from django.http import HttpResponse
from django.template.loader import render_to_string
from django.utils.text import get_valid_filename

logger = logging.getLogger(__name__)


def render_invoice_pdf(html: str) -> bytes:
    def deny_url(url, *args, **kwargs):
        raise ValueError("External resources are not allowed in invoice PDFs.")

    with ExitStack() as stack:
        if sys.platform == "win32":
            configured = os.environ.get("WEASYPRINT_DLL_DIRECTORIES")
            if configured:
                directories = [Path(path) for path in configured.split(";") if path]
            else:
                directories = [
                    Path(sys.prefix) / "Tools" / "weasyprint" / "onedir" / "weasyprint" / "_internal",
                    Path(r"C:\msys64\ucrt64\bin"),
                    Path(r"C:\msys64\mingw64\bin"),
                    Path(r"C:\Program Files\GTK3-Runtime Win64\bin"),
                ]
                directories = [path for path in directories if path.is_dir()]
            for path in directories:
                stack.enter_context(os.add_dll_directory(str(path)))
        from weasyprint import HTML

        return HTML(string=html, url_fetcher=deny_url).write_pdf()


class PdfResponseMixin:
    def get(self, request, *args, **kwargs):
        self.object = self.get_object()
        html = render_to_string(self.template_name, self.get_context_data(), request=request)
        try:
            pdf = render_invoice_pdf(html)
        except (ImportError, OSError):
            logger.exception("Document PDF renderer is unavailable")
            return HttpResponse(
                "PDF renderer unavailable. Install the WeasyPrint native dependencies or use the print page.",
                status=503, content_type="text/plain",
            )
        doc_number = (
            getattr(self.object, "bill_number", "")
            or getattr(self.object, "credit_note_number", "")
            or getattr(self.object, "debit_note_number", "")
            or f"document-{self.object.pk}"
        )
        filename = get_valid_filename(f"{doc_number}.pdf")
        response = HttpResponse(pdf, content_type="application/pdf")
        response["Content-Disposition"] = f'inline; filename="{filename}"'
        return response
