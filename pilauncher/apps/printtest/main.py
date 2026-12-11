"""Schermata iniziale del Tester stampanti: scelta del collegamento."""
from core.framework import Screen
from core.ui import ListView

from apps.nettest.history import HistoryScreen
from apps.nettest.report import ReportsList

from .common import icon_printer
from .direct import DirectScreen
from .jack import JackScreen


class PrintTest(Screen):
    title = "Tester stampanti"

    def build(self):
        items = [
            {"title": "Cavo collegato alla stampante", "subtitle": "Trova l'IP, legge lo stato, stampa di prova",
             "act": lambda: self.mgr.push(DirectScreen(self.mgr)), "chevron": True},
            {"title": "Cavo nella presa della stampante", "subtitle": "Rete e VLAN, stampante, print server, porte",
             "act": lambda: self.mgr.push(JackScreen(self.mgr)), "chevron": True},
            {"title": "Storico stampanti", "subtitle": "Prove fatte, con data e ora",
             "act": lambda: self.mgr.push(HistoryScreen(self.mgr, "print")), "chevron": True},
            {"title": "Report salvati", "subtitle": "Anche come QR o pagina web",
             "act": lambda: self.mgr.push(ReportsList(self.mgr)), "chevron": True},
        ]
        self.widgets = [ListView(self.body, items, 56, on_select=lambda it: it["act"]())]


APP = {"name": "Tester stampanti", "icon": icon_printer, "color": (200, 120, 40), "order": 9, "screen": PrintTest}
