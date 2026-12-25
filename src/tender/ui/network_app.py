"""Та же программа для доступа с других компьютеров: весь сервер закрыт паролем."""

from __future__ import annotations

from pathlib import Path

import streamlit as st
from starlette.middleware import Middleware

from tender.ui.access import PasswordGate, load_password

# Без сохранённого пароля здесь будет ошибка, и сервер не запустится.
app = st.App(
    Path(__file__).with_name("app.py"),
    middleware=[Middleware(PasswordGate, password=load_password())],
)
