"""Real Notas Recebidas page object."""

from app.portal.pages.base_notes_page import BaseNotesPage
from app.portal.selectors import RECEIVED_NOTES_PATH


class ReceivedNotesPage(BaseNotesPage):
    route_path = RECEIVED_NOTES_PATH
    menu_label = "NFS-e Recebidas"
    direction_name = "recebidas"
