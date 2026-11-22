import streamlit as st

from config.settings import APP_NAME
from src.ui.workspace import render_workspace


st.set_page_config(page_title=APP_NAME, layout="wide")
render_workspace()
