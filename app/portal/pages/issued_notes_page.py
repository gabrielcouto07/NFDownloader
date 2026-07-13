"""Real Notas Emitidas page object."""

from app.portal.pages.base_notes_page import BaseNotesPage
from app.portal.selectors import ISSUED_NOTES_PATH


class IssuedNotesPage(BaseNotesPage):
    route_path = ISSUED_NOTES_PATH
    menu_label = "NFS-e Emitidas"
    direction_name = "emitidas"
