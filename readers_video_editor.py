#!/usr/bin/env python3
"""Reader's Video Editor — cut a video or a recording by highlighting its text. The words are
transcribed on this computer (or read from a subtitle file), shown on a page; what you highlight
is kept (or cut), the cuts land in the quiet between two words, each piece gets its fades, and
ffmpeg writes the new file with a log of the cuts and an edit list. One file, PyQt5 + numpy +
soundfile; faster-whisper for the transcription. MIT licence."""

import glob
import hashlib
import html
import json
import locale
import math
import os
import platform
import re
import shutil
import subprocess
import sys
import tempfile
import textwrap
import threading
import time
import unicodedata
from pathlib import Path

import numpy as np
from PyQt5 import QtCore, QtGui, QtWidgets
from PyQt5.QtMultimedia import QMediaContent, QMediaPlayer
from PyQt5.QtMultimediaWidgets import QVideoWidget

# Hugging Face's « Xet » transfer keeps the model's data in a cache of its own and writes the file
# only at the end: no progress can be told, and a download given up starts again. The plain one
# writes as it goes (its size is the progress) and goes on from where it stopped.
os.environ.setdefault("HF_HUB_DISABLE_XET", "1")

APP = "readers-video-editor"
VERSION = "1.17.1"


def _app_dirs():
    """Settings and work folders, one place per desktop (as the other Reader's desktop apps)."""
    if sys.platform == "win32":
        base = os.path.join(os.environ.get("APPDATA") or os.path.expanduser("~"), "Readers Video Editor")
        return base, base
    if sys.platform == "darwin":
        base = os.path.expanduser("~/Library/Application Support/" + APP)
        return base, base
    return (os.path.join(os.environ.get("XDG_CONFIG_HOME", os.path.expanduser("~/.config")), APP),
            os.path.join(os.environ.get("XDG_DATA_HOME", os.path.expanduser("~/.local/share")), APP))


CONFIG_DIR, DATA_DIR = _app_dirs()
CONFIG_FILE = os.path.join(CONFIG_DIR, "config.json")
PROJECTS_DIR = os.path.join(DATA_DIR, "projects")
MODELS_DIR = os.path.join(DATA_DIR, "models")

# A gap of PAUSE_GAP seconds or more between two words becomes a token "without words" of its
# own, visible and markable like a word (music, silence, a passage the transcription dropped).
PAUSE_GAP = 2.0
# At the very start and end of the file the marker appears from EDGE_GAP on: that is where the
# microphone noises one wants to remove sit.
EDGE_GAP = 0.3
# What is removed leaves a straight cut in the picture with the shortest sound fade that keeps it
# from clicking: one word can be taken out of a sentence and the sentence still flows. Between two
# passages kept apart (the keep mode), the user may ask for a fade to black instead (PASSAGE_FADE).
SOUND_FADE = 0.03
PASSAGE_FADE = 0.5
ANTI_CLICK = 0.01           # the shortest fade, even with "fade = 0"
ESTIMATED_PLAY = 0.25       # words placed from subtitles: the quiet point is looked for on both sides
PAUSE_SPEECH = 0.15         # below, a dip is part of the speech
PAUSE_MARK = 0.25           # a pause of the voice serves as a landmark for the ends of sentences from here
SENTENCE_END = ".!?…。！？"
PUNCTUATION = SENTENCE_END + ",;:—–，、；："
CLOSERS = "»\"”’')]   」』）】"

EXT_VIDEO = {".mp4", ".m4v", ".mov", ".mkv", ".webm", ".avi", ".wmv", ".flv", ".mpg", ".mpeg", ".ts", ".mts", ".3gp", ".ogv"}
EXT_AUDIO = {".mp3", ".m4a", ".wav", ".flac", ".ogg", ".oga", ".opus", ".aac", ".wma", ".aiff", ".aif", ".amr", ".mka"}
LANGUAGES = [("", "auto"), ("fr", "Français"), ("en", "English"), ("de", "Deutsch"), ("es", "Español"), ("it", "Italiano"),
             ("pt", "Português"), ("nl", "Nederlands"), ("ru", "Русский"), ("pl", "Polski"), ("ja", "日本語"), ("zh", "中文")]
MODELS = ["tiny", "base", "small", "medium", "large-v3"]
MODEL_DEFAULT = "small"
HALLUCINATION_SILENCE = 2.0  # faster-whisper: a doubtful passage between silences this long is dropped
WORD_MAX_DUR = 3.0          # traduire.ABERRANT_WORD_MAX_DUR_SEC: no word lasts longer
WORD_RATIO = 4.0            # traduire.ABERRANT_WORD_RATIO: nor 4 times the median word of its segment
WORD_CPS = 14.0             # traduire.CHARS_PER_SECOND_ESTIMATE: the length given back to such a word


# ------------------------------------------------------------------------------------------
# Six languages, the English text as the key (the launcher's languages: en, fr, de, es, pt, ru)
# ------------------------------------------------------------------------------------------

_TR = {
 "fr": {
  "Cancel": "Annuler",
  "Choose a video or a recording, or give the address of a video online. The text appears, you highlight what you keep, or what you remove, and the edit is made for you.": "Choisissez une vidéo ou un enregistrement, ou donnez l'adresse d'une vidéo en ligne. Le texte s'affiche, vous surlignez ce que vous gardez, ou ce que vous retirez, et le montage se fait tout seul.",
  "File location, or address of a video (YouTube, X…)": "Emplacement du fichier, ou adresse d'une vidéo (YouTube, X…)",
  "Browse…": "Parcourir…",
  "Open": "Ouvrir",
  "Spoken language": "Langue parlée",
  "Resume": "Reprendre",
  "Give a file or an address.": "Indiquez un fichier ou une adresse.",
  "Video": "Vidéo",
  "Recording": "Enregistrement",
  "I highlight": "Je surligne",
  "what I keep": "ce que je garde",
  "what I cut": "ce que je coupe",
  "Highlighter": "Stabilo",
  "Eraser": "Gomme",
  "Strike out": "Rayer",
  "Strikes out a word or a passage inside what you keep": "Raye un mot ou un passage dans ce que vous gardez",
  "To take a word or a passage out of what you keep, strike it out with the other pen.": "Pour retirer un mot ou un passage de ce que vous gardez, rayez-le avec l'autre stylo.",
  "Undo": "Annuler",
  "Redo": "Rétablir",
  "Another file": "Autre fichier",
  "Text": "Texte",
  "Read": "Lire",
  "Edit": "Monter",
  "▶ Watch the edit": "▶ Voir le montage",
  "▶ Listen to the edit": "▶ Écouter le montage",
  "■ Stop": "■ Arrêter",
  "Clear all": "Tout effacer",
  "Strike the silence": "Rayer le silence",
  "Strike the %1 silences": "Rayer les %1 silences",
  "Produce": "Produire",
  "Between two kept passages": "Entre deux passages gardés",
  "Straight cut": "Coupe franche",
  "Fade to black": "Fondu au noir",
  "Fade": "Fondu",
  "What is removed (struck out or cut) always stays a straight cut.": "Ce qui est retiré (rayé ou coupé) reste toujours une coupe franche.",
  "None": "Aucun",
  "Brief (0.2 s)": "Bref (0,2 s)",
  "Normal (0.5 s)": "Normal (0,5 s)",
  "Slow (1 s)": "Lent (1 s)",
  "Very slow (1.5 s)": "Très lent (1,5 s)",
  "A video (MP4)": "Une vidéo (MP4)",
  "The sound alone (%1)": "Le son seul (%1)",
  "Produce the edit": "Produire le montage",
  "Stop": "Arrêter",
  "Edit finished": "Montage terminé",
  "Watch": "Regarder",
  "Listen": "Écouter",
  "Open the folder": "Ouvrir le dossier",
  "Close": "Fermer",
  "The transcription failed.": "La transcription a échoué.",
  "Start the transcription again": "Recommencer la transcription",
  "Open subtitles…": "Ouvrir des sous-titres…",
  "Transcribe again…": "Transcrire à nouveau…",
  "Transcribe": "Transcrire",
  "Save the text…": "Enregistrer le texte…",
  "Installing the transcription (faster-whisper, once, about 300 MB)…": "Installation de la transcription (faster-whisper, une fois, environ 300 Mo)…",
  "The transcription could not be installed: %1": "La transcription n'a pas pu être installée : %1",
  "Shortcuts: Space play/pause · ← → 5 s · S highlighter · G eraser · Ctrl+Z undo · Ctrl+R read · Ctrl+= Ctrl+- text size · Ctrl+O file · Ctrl+L address": "Raccourcis : Espace lecture/pause · ← → 5 s · S stabilo · G gomme · Ctrl+Z annuler · Ctrl+R lire · Ctrl+= Ctrl+- taille du texte · Ctrl+O fichier · Ctrl+L adresse",
  "Transcribing…": "Transcription en cours…",
  "Beside it: the log of the cuts (.txt) and the edit list (.edl).": "À côté : le journal des coupes (.txt) et la liste de montage (.edl).",
  "Looking for the words in the sound…": "Recherche des mots dans le son…",
  "auto": "auto",
  "address…": "adresse…",
  "Open an address": "Ouvrir une adresse",
  "The address of a video (YouTube, X…). It is fetched here, with its subtitles when the site has them.": "L'adresse d'une vidéo (YouTube, X…). Elle est téléchargée ici, avec ses sous-titres quand le site en a.",
  "Fetching yt-dlp (once)…": "Téléchargement de yt-dlp (une fois)…",
  "Updating yt-dlp…": "Mise à jour de yt-dlp…",
  "Downloading…": "Téléchargement…",
  "Downloading… %1 %": "Téléchargement… %1 %",
  "Joining the picture and the sound…": "Assemblage de l'image et du son…",
  "The download failed: %1": "Le téléchargement a échoué : %1",
  "no video in the answer": "pas de vidéo dans la réponse",
  "yt-dlp could not be fetched (no network?): %1": "yt-dlp n'a pas pu être téléchargé (pas de réseau ?) : %1",
  "Downloaded: %1": "Téléchargé : %1",
  "Ctrl+L address": "Ctrl+L adresse",
  "read": "lire",
  "edit": "monter",
  "save the text…": "enregistrer le texte…",
  "copy the text": "copier le texte",
  "Save the text": "Enregistrer le texte",
  "Text (*.txt)": "Texte (*.txt)",
  "Text saved: %1": "Texte enregistré : %1",
  "Text copied.": "Texte copié.",
  "speed": "vitesse",
  "open…": "ouvrir…", "subtitles…": "sous-titres…", "transcribe": "transcrire", "stop": "arrêter",
  "highlight": "stabilo", "erase": "gomme", "I highlight what I keep": "je surligne ce que je garde",
  "I highlight what I cut": "je surligne ce que je coupe", "fade": "fondu", "s": "s", "none": "aucun",
  "fade the picture to black": "fondu au noir de l'image", "export…": "exporter…", "preview the edit": "écouter le montage",
  "stop the preview": "arrêter l'écoute", "undo": "annuler", "redo": "rétablir", "language": "langue", "model": "modèle",
  "Open a video or a recording": "Ouvrir une vidéo ou un enregistrement",
  "Video and audio files": "Fichiers vidéo et audio", "Subtitles (*.srt)": "Sous-titres (*.srt)",
  "Open the subtitles of this file": "Ouvrir les sous-titres de ce fichier",
  "Drop a video, a recording or a link here, or press Ctrl+O / Ctrl+L.": "Déposez ici une vidéo, un enregistrement ou un lien, ou appuyez sur Ctrl+O / Ctrl+L.",
  "Reading the file…": "Lecture du fichier…", "Extracting the sound…": "Extraction du son…",
  "Loading the model %1 (downloaded once)…": "Chargement du modèle %1 (téléchargé une fois)…",
  "Transcribing… %1 %": "Transcription… %1 %", "Text ready: %1 words": "Texte prêt : %1 mots",
  "Text read from the subtitles: %1 words": "Texte repris des sous-titres : %1 mots",
  "The transcription needs faster-whisper: pip install faster-whisper — or open a subtitle file.": "La transcription demande faster-whisper : pip install faster-whisper — ou ouvrez un fichier de sous-titres.",
  "ffmpeg was not found. Install it (ffmpeg.org) and start again.": "ffmpeg est introuvable. Installez-le (ffmpeg.org) et relancez.",
  "This file cannot be read.": "Ce fichier ne peut pas être lu.", "No speech was found in this file.": "Aucune parole trouvée dans ce fichier.",
  "No subtitle in this file.": "Aucun sous-titre dans ce fichier.",
  "Drag over the text to highlight what you keep.": "Glissez sur le texte pour surligner ce que vous gardez.",
  "Drag over the text to strike what you remove: the edit keeps all the rest.": "Glissez sur le texte pour rayer ce que vous retirez : le montage garde tout le reste.",
  "A click on a word plays from there. A click on a passage without words marks it. A double click takes the whole sentence. For a long passage, click its first word, then its last one with Shift held.":
    "Un clic sur un mot lance la lecture à cet endroit. Un clic sur un passage sans paroles le marque. Un double clic prend la phrase entière. Pour un long passage, cliquez sur son premier mot puis, majuscule enfoncée, sur son dernier.",
  "Nothing highlighted": "Rien de surligné", "Nothing struck": "Rien de rayé", "Nothing is left": "Il ne reste rien",
  "Edit of %1": "Montage de %1", "%1 passage": "%1 passage", "%1 passages": "%1 passages", "out of %1": "sur %1",
  "%1 cut": "%1 coupe", "%1 cuts": "%1 coupes", "%1 less out of %2": "%1 en moins sur %2",
  "Without words": "Sans paroles", "Start": "Début", "Fin": "Fin", "End": "Fin", "without words": "sans paroles",
  "Export the edit": "Exporter le montage", "Piece %1 of %2": "Passage %1 sur %2", "Joining": "Assemblage",
  "Taking the passages": "Prélèvement des passages", "Reading the sound": "Lecture du son", "Downloading the model that places the words (%1, once)… %2 %": "Téléchargement du modèle qui place les mots (%1, une fois)… %2 %", "Placing the cuts on the words… %1 / %2": "Placement des coupes sur les mots… %1 / %2", "Cuts": "Coupes", "%1 placed between the words as the sound says them": "%1 placées entre les mots tels que le son les dit", "on the word times of the transcription": "sur les temps des mots de la transcription", "Encoding": "Encodage", "Exporting… %1 %": "Exportation… %1 %",
  "Done: %1 (%2). Beside it, the log of the cuts (.txt) and the edit list (.edl).": "Fait : %1 (%2). À côté, le journal des coupes (.txt) et la liste de montage (.edl).",
  "The edit could not be made: %1": "Le montage n'a pas pu être produit : %1", "Cancelled.": "Annulé.",
  "white on black / black on white": "blanc sur noir / noir sur blanc", "larger text": "texte plus grand", "smaller text": "texte plus petit",
  "remove": "retirer", "keep": "garder", "sound": "son", "video": "vidéo",
  "LOG OF THE CUTS": "JOURNAL DES COUPES", "Original file": "Fichier d'origine", "duration %1": "durée %1",
  "Edit produced": "Montage produit", "duration %1, on %2": "durée %1, le %2", "Setting": "Réglage",
  "the marked text is removed, all the rest is kept": "le texte marqué est retiré, tout le reste est gardé", "the marked text is kept": "le texte marqué est gardé",
  "Fade asked": "Fondu demandé", "(the sound fade never bites a word: it is shorter when the cut is tight)": "(le fondu du son ne mord jamais sur un mot : il est plus court quand la coupe est serrée)",
  "Picture": "Image", "straight cuts": "coupes franches", "fade to black between two kept passages (%1), straight cut where something is removed": "fondu au noir entre deux passages gardés (%1), coupe franche là où quelque chose est retiré",
  "Pieces kept": "Morceaux gardés", "Removed in all": "Retiré en tout", "Times are hours:minutes:seconds.thousandths.": "Les instants sont en heures:minutes:secondes.millièmes.",
  "REMOVED": "RETIRÉ", "(without words)": "(sans paroles)", "PIECE %1": "MORCEAU %1", "in the original": "dans l'origine", "in the edit": "dans le montage",
  "fade in %1, fade out %2": "fondu d'entrée %1, fondu de sortie %2", "fade in": "entrée en fondu", "straight in": "entrée franche",
  "fade out to black": "sortie en fondu au noir", "straight out": "sortie franche", "straight in and out": "entrée et sortie franches", "text": "texte",
  "[%1 without words]": "[%1 sans paroles]", "Shortcuts: Space play/pause · ← → 5 s · S highlight · G erase · Ctrl+Z undo · Ctrl+Y redo · Ctrl+T ink · Ctrl+= Ctrl+- text size":
    "Raccourcis : Espace lecture/pause · ← → 5 s · S stabilo · G gomme · Ctrl+Z annuler · Ctrl+Y rétablir · Ctrl+T encre · Ctrl+= Ctrl+- taille du texte",
  "The sound of this file cannot be played here, the text still works and the export too.": "Le son de ce fichier ne peut pas être joué ici ; le texte et l'exportation marchent quand même.",
  "subtitles": "sous-titres", "transcription": "transcription",
 },
 "de": {
  "Cancel": "Abbrechen",
  "Choose a video or a recording, or give the address of a video online. The text appears, you highlight what you keep, or what you remove, and the edit is made for you.": "Wählen Sie ein Video oder eine Aufnahme, oder geben Sie die Adresse eines Videos im Netz an. Der Text erscheint, Sie markieren, was Sie behalten oder was wegfällt, und der Schnitt macht sich von selbst.",
  "File location, or address of a video (YouTube, X…)": "Speicherort der Datei, oder Adresse eines Videos (YouTube, X…)",
  "Browse…": "Durchsuchen…",
  "Open": "Öffnen",
  "Spoken language": "Gesprochene Sprache",
  "Resume": "Weitermachen",
  "Give a file or an address.": "Geben Sie eine Datei oder eine Adresse an.",
  "Video": "Video",
  "Recording": "Aufnahme",
  "I highlight": "Ich markiere",
  "what I keep": "was bleibt",
  "what I cut": "was wegfällt",
  "Highlighter": "Marker",
  "Eraser": "Radierer",
  "Strike out": "Streichen",
  "Strikes out a word or a passage inside what you keep": "Streicht ein Wort oder eine Stelle in dem, was bleibt",
  "To take a word or a passage out of what you keep, strike it out with the other pen.": "Um ein Wort oder eine Stelle aus dem Behaltenen zu nehmen, streichen Sie es mit dem anderen Stift.",
  "Undo": "Rückgängig",
  "Redo": "Wiederholen",
  "Another file": "Andere Datei",
  "Text": "Text",
  "Read": "Lesen",
  "Edit": "Schneiden",
  "▶ Watch the edit": "▶ Schnitt ansehen",
  "▶ Listen to the edit": "▶ Schnitt anhören",
  "■ Stop": "■ Stopp",
  "Clear all": "Alles löschen",
  "Strike the silence": "Die Stille streichen",
  "Strike the %1 silences": "Die %1 Stillen streichen",
  "Produce": "Erzeugen",
  "Between two kept passages": "Zwischen zwei behaltenen Stellen",
  "Straight cut": "Harter Schnitt",
  "Fade to black": "Schwarzblende",
  "Fade": "Blende",
  "What is removed (struck out or cut) always stays a straight cut.": "Was wegfällt (gestrichen oder geschnitten), bleibt immer ein harter Schnitt.",
  "None": "Keine",
  "Brief (0.2 s)": "Kurz (0,2 s)",
  "Normal (0.5 s)": "Normal (0,5 s)",
  "Slow (1 s)": "Langsam (1 s)",
  "Very slow (1.5 s)": "Sehr langsam (1,5 s)",
  "A video (MP4)": "Ein Video (MP4)",
  "The sound alone (%1)": "Nur der Ton (%1)",
  "Produce the edit": "Schnitt erzeugen",
  "Stop": "Stopp",
  "Edit finished": "Schnitt fertig",
  "Watch": "Ansehen",
  "Listen": "Anhören",
  "Open the folder": "Ordner öffnen",
  "Close": "Schließen",
  "The transcription failed.": "Die Transkription ist fehlgeschlagen.",
  "Start the transcription again": "Transkription neu starten",
  "Open subtitles…": "Untertitel öffnen…",
  "Transcribe again…": "Neu transkribieren…",
  "Transcribe": "Transkribieren",
  "Save the text…": "Text speichern…",
  "Installing the transcription (faster-whisper, once, about 300 MB)…": "Die Transkription wird installiert (faster-whisper, einmalig, etwa 300 MB)…",
  "The transcription could not be installed: %1": "Die Transkription konnte nicht installiert werden: %1",
  "Shortcuts: Space play/pause · ← → 5 s · S highlighter · G eraser · Ctrl+Z undo · Ctrl+R read · Ctrl+= Ctrl+- text size · Ctrl+O file · Ctrl+L address": "Tasten: Leertaste Wiedergabe/Pause · ← → 5 s · S Marker · G Radierer · Strg+Z rückgängig · Strg+R lesen · Strg+= Strg+- Textgröße · Strg+O Datei · Strg+L Adresse",
  "Transcribing…": "Transkription läuft…",
  "Beside it: the log of the cuts (.txt) and the edit list (.edl).": "Daneben: das Protokoll der Schnitte (.txt) und die Schnittliste (.edl).",
  "Looking for the words in the sound…": "Die Wörter werden im Ton gesucht…",
  "auto": "auto",
  "address…": "Adresse…",
  "Open an address": "Eine Adresse öffnen",
  "The address of a video (YouTube, X…). It is fetched here, with its subtitles when the site has them.": "Die Adresse eines Videos (YouTube, X…). Es wird hierher geladen, mit seinen Untertiteln, wenn die Seite welche hat.",
  "Fetching yt-dlp (once)…": "yt-dlp wird geladen (einmalig)…",
  "Updating yt-dlp…": "yt-dlp wird aktualisiert…",
  "Downloading…": "Wird heruntergeladen…",
  "Downloading… %1 %": "Wird heruntergeladen… %1 %",
  "Joining the picture and the sound…": "Bild und Ton werden zusammengefügt…",
  "The download failed: %1": "Der Download ist fehlgeschlagen: %1",
  "no video in the answer": "kein Video in der Antwort",
  "yt-dlp could not be fetched (no network?): %1": "yt-dlp konnte nicht geladen werden (kein Netz?): %1",
  "Downloaded: %1": "Heruntergeladen: %1",
  "Ctrl+L address": "Strg+L Adresse",
  "read": "lesen",
  "edit": "schneiden",
  "save the text…": "Text speichern…",
  "copy the text": "Text kopieren",
  "Save the text": "Text speichern",
  "Text (*.txt)": "Text (*.txt)",
  "Text saved: %1": "Text gespeichert: %1",
  "Text copied.": "Text kopiert.",
  "speed": "Tempo",
  "open…": "öffnen…", "subtitles…": "Untertitel…", "transcribe": "transkribieren", "stop": "stopp",
  "highlight": "Marker", "erase": "Radierer", "I highlight what I keep": "ich markiere, was bleibt",
  "I highlight what I cut": "ich markiere, was wegfällt", "fade": "Blende", "s": "s", "none": "keine",
  "fade the picture to black": "Bild nach Schwarz blenden", "export…": "exportieren…", "preview the edit": "Schnitt anhören",
  "stop the preview": "Anhören beenden", "undo": "rückgängig", "redo": "wiederholen", "language": "Sprache", "model": "Modell",
  "Open a video or a recording": "Ein Video oder eine Aufnahme öffnen",
  "Video and audio files": "Video- und Audiodateien", "Subtitles (*.srt)": "Untertitel (*.srt)",
  "Open the subtitles of this file": "Die Untertitel dieser Datei öffnen",
  "Drop a video, a recording or a link here, or press Ctrl+O / Ctrl+L.": "Ein Video, eine Aufnahme oder einen Link hierher ziehen, oder Strg+O / Strg+L drücken.",
  "Reading the file…": "Datei wird gelesen…", "Extracting the sound…": "Ton wird ausgelesen…",
  "Loading the model %1 (downloaded once)…": "Modell %1 wird geladen (einmal heruntergeladen)…",
  "Transcribing… %1 %": "Transkription… %1 %", "Text ready: %1 words": "Text bereit: %1 Wörter",
  "Text read from the subtitles: %1 words": "Text aus den Untertiteln: %1 Wörter",
  "The transcription needs faster-whisper: pip install faster-whisper — or open a subtitle file.": "Die Transkription braucht faster-whisper: pip install faster-whisper — oder eine Untertiteldatei öffnen.",
  "ffmpeg was not found. Install it (ffmpeg.org) and start again.": "ffmpeg wurde nicht gefunden. Installieren (ffmpeg.org) und neu starten.",
  "This file cannot be read.": "Diese Datei kann nicht gelesen werden.", "No speech was found in this file.": "Keine Sprache in dieser Datei gefunden.",
  "No subtitle in this file.": "Kein Untertitel in dieser Datei.",
  "Drag over the text to highlight what you keep.": "Über den Text ziehen, um zu markieren, was bleibt.",
  "Drag over the text to strike what you remove: the edit keeps all the rest.": "Über den Text ziehen, um durchzustreichen, was wegfällt: der Schnitt behält alles andere.",
  "A click on a word plays from there. A click on a passage without words marks it. A double click takes the whole sentence. For a long passage, click its first word, then its last one with Shift held.":
    "Ein Klick auf ein Wort spielt ab dort. Ein Klick auf eine Stelle ohne Worte markiert sie. Ein Doppelklick nimmt den ganzen Satz. Für eine lange Stelle: erstes Wort anklicken, dann mit gedrückter Umschalttaste das letzte.",
  "Nothing highlighted": "Nichts markiert", "Nothing struck": "Nichts durchgestrichen", "Nothing is left": "Nichts bleibt übrig",
  "Edit of %1": "Schnitt von %1", "%1 passage": "%1 Stelle", "%1 passages": "%1 Stellen", "out of %1": "von %1",
  "%1 cut": "%1 Schnitt", "%1 cuts": "%1 Schnitte", "%1 less out of %2": "%1 weniger von %2",
  "Without words": "Ohne Worte", "Start": "Anfang", "End": "Ende", "without words": "ohne Worte",
  "Export the edit": "Schnitt exportieren", "Piece %1 of %2": "Stück %1 von %2", "Joining": "Zusammenfügen",
  "Taking the passages": "Stellen werden entnommen", "Reading the sound": "Ton wird gelesen", "Downloading the model that places the words (%1, once)… %2 %": "Das Modell, das die Wörter setzt, wird geladen (%1, einmal)… %2 %", "Placing the cuts on the words… %1 / %2": "Die Schnitte werden auf die Wörter gesetzt… %1 / %2", "Cuts": "Schnitte", "%1 placed between the words as the sound says them": "%1 zwischen die Wörter gesetzt, wie der Ton sie spricht", "on the word times of the transcription": "nach den Wortzeiten der Transkription", "Encoding": "Kodierung", "Exporting… %1 %": "Export… %1 %",
  "Done: %1 (%2). Beside it, the log of the cuts (.txt) and the edit list (.edl).": "Fertig: %1 (%2). Daneben das Schnittprotokoll (.txt) und die Schnittliste (.edl).",
  "The edit could not be made: %1": "Der Schnitt konnte nicht erstellt werden: %1", "Cancelled.": "Abgebrochen.",
  "white on black / black on white": "weiss auf schwarz / schwarz auf weiss", "larger text": "grösserer Text", "smaller text": "kleinerer Text",
  "remove": "entfernen", "keep": "behalten", "sound": "Ton", "video": "Video",
  "LOG OF THE CUTS": "SCHNITTPROTOKOLL", "Original file": "Originaldatei", "duration %1": "Dauer %1",
  "Edit produced": "Erstellter Schnitt", "duration %1, on %2": "Dauer %1, am %2", "Setting": "Einstellung",
  "the marked text is removed, all the rest is kept": "der markierte Text fällt weg, alles andere bleibt", "the marked text is kept": "der markierte Text bleibt",
  "Fade asked": "Gewünschte Blende", "(the sound fade never bites a word: it is shorter when the cut is tight)": "(die Tonblende schneidet nie in ein Wort: sie ist kürzer, wenn der Schnitt eng ist)",
  "Picture": "Bild", "straight cuts": "harte Schnitte", "fade to black between two kept passages (%1), straight cut where something is removed": "Schwarzblende zwischen zwei behaltenen Stellen (%1), harter Schnitt, wo etwas wegfällt",
  "Pieces kept": "Behaltene Stücke", "Removed in all": "Insgesamt entfernt", "Times are hours:minutes:seconds.thousandths.": "Zeiten in Stunden:Minuten:Sekunden.Tausendstel.",
  "REMOVED": "ENTFERNT", "(without words)": "(ohne Worte)", "PIECE %1": "STÜCK %1", "in the original": "im Original", "in the edit": "im Schnitt",
  "fade in %1, fade out %2": "Einblende %1, Ausblende %2", "fade in": "Einblende", "straight in": "harter Einstieg",
  "fade out to black": "Ausblende nach Schwarz", "straight out": "harter Ausstieg", "straight in and out": "harter Ein- und Ausstieg", "text": "Text",
  "[%1 without words]": "[%1 ohne Worte]", "Shortcuts: Space play/pause · ← → 5 s · S highlight · G erase · Ctrl+Z undo · Ctrl+Y redo · Ctrl+T ink · Ctrl+= Ctrl+- text size":
    "Tasten: Leertaste Wiedergabe/Pause · ← → 5 s · S Marker · G Radierer · Strg+Z rückgängig · Strg+Y wiederholen · Strg+T Tinte · Strg+= Strg+- Textgrösse",
  "The sound of this file cannot be played here, the text still works and the export too.": "Der Ton dieser Datei kann hier nicht abgespielt werden; Text und Export funktionieren trotzdem.",
  "subtitles": "Untertitel", "transcription": "Transkription",
 },
 "es": {
  "Cancel": "Cancelar",
  "Choose a video or a recording, or give the address of a video online. The text appears, you highlight what you keep, or what you remove, and the edit is made for you.": "Elija un vídeo o una grabación, o dé la dirección de un vídeo en línea. El texto aparece, usted marca lo que conserva, o lo que quita, y el montaje se hace solo.",
  "File location, or address of a video (YouTube, X…)": "Ubicación del archivo, o dirección de un vídeo (YouTube, X…)",
  "Browse…": "Examinar…",
  "Open": "Abrir",
  "Spoken language": "Idioma hablado",
  "Resume": "Retomar",
  "Give a file or an address.": "Indique un archivo o una dirección.",
  "Video": "Vídeo",
  "Recording": "Grabación",
  "I highlight": "Marco",
  "what I keep": "lo que conservo",
  "what I cut": "lo que quito",
  "Highlighter": "Marcador",
  "Eraser": "Goma",
  "Strike out": "Tachar",
  "Strikes out a word or a passage inside what you keep": "Tacha una palabra o un pasaje dentro de lo que guarda",
  "To take a word or a passage out of what you keep, strike it out with the other pen.": "Para quitar una palabra o un pasaje de lo que guarda, táchelo con el otro rotulador.",
  "Undo": "Deshacer",
  "Redo": "Rehacer",
  "Another file": "Otro archivo",
  "Text": "Texto",
  "Read": "Leer",
  "Edit": "Montar",
  "▶ Watch the edit": "▶ Ver el montaje",
  "▶ Listen to the edit": "▶ Escuchar el montaje",
  "■ Stop": "■ Detener",
  "Clear all": "Borrar todo",
  "Strike the silence": "Tachar el silencio",
  "Strike the %1 silences": "Tachar los %1 silencios",
  "Produce": "Producir",
  "Between two kept passages": "Entre dos pasajes guardados",
  "Straight cut": "Corte seco",
  "Fade to black": "Fundido a negro",
  "Fade": "Fundido",
  "What is removed (struck out or cut) always stays a straight cut.": "Lo que se quita (tachado o cortado) siempre queda como corte seco.",
  "None": "Ninguno",
  "Brief (0.2 s)": "Breve (0,2 s)",
  "Normal (0.5 s)": "Normal (0,5 s)",
  "Slow (1 s)": "Lento (1 s)",
  "Very slow (1.5 s)": "Muy lento (1,5 s)",
  "A video (MP4)": "Un vídeo (MP4)",
  "The sound alone (%1)": "Solo el sonido (%1)",
  "Produce the edit": "Producir el montaje",
  "Stop": "Detener",
  "Edit finished": "Montaje terminado",
  "Watch": "Ver",
  "Listen": "Escuchar",
  "Open the folder": "Abrir la carpeta",
  "Close": "Cerrar",
  "The transcription failed.": "La transcripción ha fallado.",
  "Start the transcription again": "Reiniciar la transcripción",
  "Open subtitles…": "Abrir subtítulos…",
  "Transcribe again…": "Transcribir de nuevo…",
  "Transcribe": "Transcribir",
  "Save the text…": "Guardar el texto…",
  "Installing the transcription (faster-whisper, once, about 300 MB)…": "Instalando la transcripción (faster-whisper, una vez, unos 300 MB)…",
  "The transcription could not be installed: %1": "No se pudo instalar la transcripción: %1",
  "Shortcuts: Space play/pause · ← → 5 s · S highlighter · G eraser · Ctrl+Z undo · Ctrl+R read · Ctrl+= Ctrl+- text size · Ctrl+O file · Ctrl+L address": "Atajos: Espacio reproducir/pausa · ← → 5 s · S marcador · G goma · Ctrl+Z deshacer · Ctrl+R leer · Ctrl+= Ctrl+- tamaño del texto · Ctrl+O archivo · Ctrl+L dirección",
  "Transcribing…": "Transcribiendo…",
  "Beside it: the log of the cuts (.txt) and the edit list (.edl).": "Al lado: el registro de los cortes (.txt) y la lista de montaje (.edl).",
  "Looking for the words in the sound…": "Buscando las palabras en el sonido…",
  "auto": "auto",
  "address…": "dirección…",
  "Open an address": "Abrir una dirección",
  "The address of a video (YouTube, X…). It is fetched here, with its subtitles when the site has them.": "La dirección de un vídeo (YouTube, X…). Se descarga aquí, con sus subtítulos cuando el sitio los tiene.",
  "Fetching yt-dlp (once)…": "Descargando yt-dlp (una vez)…",
  "Updating yt-dlp…": "Actualizando yt-dlp…",
  "Downloading…": "Descargando…",
  "Downloading… %1 %": "Descargando… %1 %",
  "Joining the picture and the sound…": "Uniendo la imagen y el sonido…",
  "The download failed: %1": "La descarga ha fallado: %1",
  "no video in the answer": "ningún vídeo en la respuesta",
  "yt-dlp could not be fetched (no network?): %1": "No se pudo descargar yt-dlp (¿sin red?): %1",
  "Downloaded: %1": "Descargado: %1",
  "Ctrl+L address": "Ctrl+L dirección",
  "read": "leer",
  "edit": "montar",
  "save the text…": "guardar el texto…",
  "copy the text": "copiar el texto",
  "Save the text": "Guardar el texto",
  "Text (*.txt)": "Texto (*.txt)",
  "Text saved: %1": "Texto guardado: %1",
  "Text copied.": "Texto copiado.",
  "speed": "velocidad",
  "open…": "abrir…", "subtitles…": "subtítulos…", "transcribe": "transcribir", "stop": "parar",
  "highlight": "marcador", "erase": "goma", "I highlight what I keep": "marco lo que guardo",
  "I highlight what I cut": "marco lo que quito", "fade": "fundido", "s": "s", "none": "ninguno",
  "fade the picture to black": "fundir la imagen a negro", "export…": "exportar…", "preview the edit": "escuchar el montaje",
  "stop the preview": "parar la escucha", "undo": "deshacer", "redo": "rehacer", "language": "idioma", "model": "modelo",
  "Open a video or a recording": "Abrir un vídeo o una grabación",
  "Video and audio files": "Archivos de vídeo y audio", "Subtitles (*.srt)": "Subtítulos (*.srt)",
  "Open the subtitles of this file": "Abrir los subtítulos de este archivo",
  "Drop a video, a recording or a link here, or press Ctrl+O / Ctrl+L.": "Suelte aquí un vídeo, una grabación o un enlace, o pulse Ctrl+O / Ctrl+L.",
  "Reading the file…": "Leyendo el archivo…", "Extracting the sound…": "Extrayendo el sonido…",
  "Loading the model %1 (downloaded once)…": "Cargando el modelo %1 (descargado una vez)…",
  "Transcribing… %1 %": "Transcribiendo… %1 %", "Text ready: %1 words": "Texto listo: %1 palabras",
  "Text read from the subtitles: %1 words": "Texto tomado de los subtítulos: %1 palabras",
  "The transcription needs faster-whisper: pip install faster-whisper — or open a subtitle file.": "La transcripción necesita faster-whisper: pip install faster-whisper — o abra un archivo de subtítulos.",
  "ffmpeg was not found. Install it (ffmpeg.org) and start again.": "No se encontró ffmpeg. Instálelo (ffmpeg.org) y vuelva a abrir.",
  "This file cannot be read.": "Este archivo no se puede leer.", "No speech was found in this file.": "No se encontró habla en este archivo.",
  "No subtitle in this file.": "No hay subtítulos en este archivo.",
  "Drag over the text to highlight what you keep.": "Arrastre sobre el texto para marcar lo que guarda.",
  "Drag over the text to strike what you remove: the edit keeps all the rest.": "Arrastre sobre el texto para tachar lo que quita: el montaje guarda todo lo demás.",
  "A click on a word plays from there. A click on a passage without words marks it. A double click takes the whole sentence. For a long passage, click its first word, then its last one with Shift held.":
    "Un clic en una palabra reproduce desde ahí. Un clic en un pasaje sin palabras lo marca. Un doble clic toma la frase entera. Para un pasaje largo, pulse su primera palabra y luego la última con Mayús pulsada.",
  "Nothing highlighted": "Nada marcado", "Nothing struck": "Nada tachado", "Nothing is left": "No queda nada",
  "Edit of %1": "Montaje de %1", "%1 passage": "%1 pasaje", "%1 passages": "%1 pasajes", "out of %1": "de %1",
  "%1 cut": "%1 corte", "%1 cuts": "%1 cortes", "%1 less out of %2": "%1 menos de %2",
  "Without words": "Sin palabras", "Start": "Inicio", "End": "Fin", "without words": "sin palabras",
  "Export the edit": "Exportar el montaje", "Piece %1 of %2": "Pasaje %1 de %2", "Joining": "Ensamblado",
  "Taking the passages": "Tomando los pasajes", "Reading the sound": "Leyendo el sonido", "Downloading the model that places the words (%1, once)… %2 %": "Descargando el modelo que sitúa las palabras (%1, una vez)… %2 %", "Placing the cuts on the words… %1 / %2": "Situando los cortes en las palabras… %1 / %2", "Cuts": "Cortes", "%1 placed between the words as the sound says them": "%1 situados entre las palabras tal como el sonido las dice", "on the word times of the transcription": "según los tiempos de las palabras de la transcripción", "Encoding": "Codificación", "Exporting… %1 %": "Exportando… %1 %",
  "Done: %1 (%2). Beside it, the log of the cuts (.txt) and the edit list (.edl).": "Hecho: %1 (%2). Al lado, el registro de cortes (.txt) y la lista de montaje (.edl).",
  "The edit could not be made: %1": "No se pudo producir el montaje: %1", "Cancelled.": "Cancelado.",
  "white on black / black on white": "blanco sobre negro / negro sobre blanco", "larger text": "texto más grande", "smaller text": "texto más pequeño",
  "remove": "quitar", "keep": "guardar", "sound": "sonido", "video": "vídeo",
  "LOG OF THE CUTS": "REGISTRO DE CORTES", "Original file": "Archivo original", "duration %1": "duración %1",
  "Edit produced": "Montaje producido", "duration %1, on %2": "duración %1, el %2", "Setting": "Ajuste",
  "the marked text is removed, all the rest is kept": "el texto marcado se quita, todo lo demás se guarda", "the marked text is kept": "el texto marcado se guarda",
  "Fade asked": "Fundido pedido", "(the sound fade never bites a word: it is shorter when the cut is tight)": "(el fundido del sonido nunca muerde una palabra: es más corto cuando el corte es ajustado)",
  "Picture": "Imagen", "straight cuts": "cortes secos", "fade to black between two kept passages (%1), straight cut where something is removed": "fundido a negro entre dos pasajes guardados (%1), corte seco donde se quita algo",
  "Pieces kept": "Pasajes guardados", "Removed in all": "Quitado en total", "Times are hours:minutes:seconds.thousandths.": "Los instantes van en horas:minutos:segundos.milésimas.",
  "REMOVED": "QUITADO", "(without words)": "(sin palabras)", "PIECE %1": "PASAJE %1", "in the original": "en el original", "in the edit": "en el montaje",
  "fade in %1, fade out %2": "entrada %1, salida %2", "fade in": "entrada en fundido", "straight in": "entrada seca",
  "fade out to black": "salida en fundido a negro", "straight out": "salida seca", "straight in and out": "entrada y salida secas", "text": "texto",
  "[%1 without words]": "[%1 sin palabras]", "Shortcuts: Space play/pause · ← → 5 s · S highlight · G erase · Ctrl+Z undo · Ctrl+Y redo · Ctrl+T ink · Ctrl+= Ctrl+- text size":
    "Atajos: Espacio reproducir/pausa · ← → 5 s · S marcador · G goma · Ctrl+Z deshacer · Ctrl+Y rehacer · Ctrl+T tinta · Ctrl+= Ctrl+- tamaño del texto",
  "The sound of this file cannot be played here, the text still works and the export too.": "El sonido de este archivo no puede reproducirse aquí; el texto y la exportación funcionan igual.",
  "subtitles": "subtítulos", "transcription": "transcripción",
 },
 "pt": {
  "Cancel": "Cancelar",
  "Choose a video or a recording, or give the address of a video online. The text appears, you highlight what you keep, or what you remove, and the edit is made for you.": "Escolha um vídeo ou uma gravação, ou dê o endereço de um vídeo em linha. O texto aparece, você marca o que guarda, ou o que retira, e a montagem faz-se sozinha.",
  "File location, or address of a video (YouTube, X…)": "Localização do ficheiro, ou endereço de um vídeo (YouTube, X…)",
  "Browse…": "Procurar…",
  "Open": "Abrir",
  "Spoken language": "Língua falada",
  "Resume": "Retomar",
  "Give a file or an address.": "Indique um ficheiro ou um endereço.",
  "Video": "Vídeo",
  "Recording": "Gravação",
  "I highlight": "Eu marco",
  "what I keep": "o que guardo",
  "what I cut": "o que retiro",
  "Highlighter": "Marcador",
  "Eraser": "Borracha",
  "Strike out": "Riscar",
  "Strikes out a word or a passage inside what you keep": "Risca uma palavra ou uma passagem dentro do que fica",
  "To take a word or a passage out of what you keep, strike it out with the other pen.": "Para tirar uma palavra ou uma passagem do que fica, risque-a com a outra caneta.",
  "Undo": "Anular",
  "Redo": "Refazer",
  "Another file": "Outro ficheiro",
  "Text": "Texto",
  "Read": "Ler",
  "Edit": "Montar",
  "▶ Watch the edit": "▶ Ver a montagem",
  "▶ Listen to the edit": "▶ Ouvir a montagem",
  "■ Stop": "■ Parar",
  "Clear all": "Apagar tudo",
  "Strike the silence": "Riscar o silêncio",
  "Strike the %1 silences": "Riscar os %1 silêncios",
  "Produce": "Produzir",
  "Between two kept passages": "Entre duas passagens guardadas",
  "Straight cut": "Corte seco",
  "Fade to black": "Fundido para preto",
  "Fade": "Fundido",
  "What is removed (struck out or cut) always stays a straight cut.": "O que sai (riscado ou cortado) fica sempre um corte seco.",
  "None": "Nenhum",
  "Brief (0.2 s)": "Breve (0,2 s)",
  "Normal (0.5 s)": "Normal (0,5 s)",
  "Slow (1 s)": "Lento (1 s)",
  "Very slow (1.5 s)": "Muito lento (1,5 s)",
  "A video (MP4)": "Um vídeo (MP4)",
  "The sound alone (%1)": "Só o som (%1)",
  "Produce the edit": "Produzir a montagem",
  "Stop": "Parar",
  "Edit finished": "Montagem terminada",
  "Watch": "Ver",
  "Listen": "Ouvir",
  "Open the folder": "Abrir a pasta",
  "Close": "Fechar",
  "The transcription failed.": "A transcrição falhou.",
  "Start the transcription again": "Recomeçar a transcrição",
  "Open subtitles…": "Abrir legendas…",
  "Transcribe again…": "Transcrever de novo…",
  "Transcribe": "Transcrever",
  "Save the text…": "Guardar o texto…",
  "Installing the transcription (faster-whisper, once, about 300 MB)…": "A instalar a transcrição (faster-whisper, uma vez, cerca de 300 MB)…",
  "The transcription could not be installed: %1": "Não foi possível instalar a transcrição: %1",
  "Shortcuts: Space play/pause · ← → 5 s · S highlighter · G eraser · Ctrl+Z undo · Ctrl+R read · Ctrl+= Ctrl+- text size · Ctrl+O file · Ctrl+L address": "Atalhos: Espaço reproduzir/pausa · ← → 5 s · S marcador · G borracha · Ctrl+Z anular · Ctrl+R ler · Ctrl+= Ctrl+- tamanho do texto · Ctrl+O ficheiro · Ctrl+L endereço",
  "Transcribing…": "A transcrever…",
  "Beside it: the log of the cuts (.txt) and the edit list (.edl).": "Ao lado: o registo dos cortes (.txt) e a lista de montagem (.edl).",
  "Looking for the words in the sound…": "A procurar as palavras no som…",
  "auto": "auto",
  "address…": "endereço…",
  "Open an address": "Abrir um endereço",
  "The address of a video (YouTube, X…). It is fetched here, with its subtitles when the site has them.": "O endereço de um vídeo (YouTube, X…). É descarregado aqui, com as legendas quando o site as tem.",
  "Fetching yt-dlp (once)…": "A descarregar o yt-dlp (uma vez)…",
  "Updating yt-dlp…": "A atualizar o yt-dlp…",
  "Downloading…": "A descarregar…",
  "Downloading… %1 %": "A descarregar… %1 %",
  "Joining the picture and the sound…": "A juntar a imagem e o som…",
  "The download failed: %1": "A transferência falhou: %1",
  "no video in the answer": "nenhum vídeo na resposta",
  "yt-dlp could not be fetched (no network?): %1": "Não foi possível descarregar o yt-dlp (sem rede?): %1",
  "Downloaded: %1": "Descarregado: %1",
  "Ctrl+L address": "Ctrl+L endereço",
  "read": "ler",
  "edit": "montar",
  "save the text…": "guardar o texto…",
  "copy the text": "copiar o texto",
  "Save the text": "Guardar o texto",
  "Text (*.txt)": "Texto (*.txt)",
  "Text saved: %1": "Texto guardado: %1",
  "Text copied.": "Texto copiado.",
  "speed": "velocidade",
  "open…": "abrir…", "subtitles…": "legendas…", "transcribe": "transcrever", "stop": "parar",
  "highlight": "marcador", "erase": "borracha", "I highlight what I keep": "marco o que fica",
  "I highlight what I cut": "marco o que sai", "fade": "fundido", "s": "s", "none": "nenhum",
  "fade the picture to black": "fundir a imagem para preto", "export…": "exportar…", "preview the edit": "ouvir a montagem",
  "stop the preview": "parar a audição", "undo": "anular", "redo": "refazer", "language": "língua", "model": "modelo",
  "Open a video or a recording": "Abrir um vídeo ou uma gravação",
  "Video and audio files": "Ficheiros de vídeo e áudio", "Subtitles (*.srt)": "Legendas (*.srt)",
  "Open the subtitles of this file": "Abrir as legendas deste ficheiro",
  "Drop a video, a recording or a link here, or press Ctrl+O / Ctrl+L.": "Largue aqui um vídeo, uma gravação ou uma ligação, ou prima Ctrl+O / Ctrl+L.",
  "Reading the file…": "A ler o ficheiro…", "Extracting the sound…": "A extrair o som…",
  "Loading the model %1 (downloaded once)…": "A carregar o modelo %1 (descarregado uma vez)…",
  "Transcribing… %1 %": "A transcrever… %1 %", "Text ready: %1 words": "Texto pronto: %1 palavras",
  "Text read from the subtitles: %1 words": "Texto tirado das legendas: %1 palavras",
  "The transcription needs faster-whisper: pip install faster-whisper — or open a subtitle file.": "A transcrição precisa do faster-whisper: pip install faster-whisper — ou abra um ficheiro de legendas.",
  "ffmpeg was not found. Install it (ffmpeg.org) and start again.": "O ffmpeg não foi encontrado. Instale-o (ffmpeg.org) e abra de novo.",
  "This file cannot be read.": "Este ficheiro não pode ser lido.", "No speech was found in this file.": "Não há fala neste ficheiro.",
  "No subtitle in this file.": "Não há legendas neste ficheiro.",
  "Drag over the text to highlight what you keep.": "Arraste sobre o texto para marcar o que fica.",
  "Drag over the text to strike what you remove: the edit keeps all the rest.": "Arraste sobre o texto para riscar o que sai: a montagem guarda tudo o resto.",
  "A click on a word plays from there. A click on a passage without words marks it. A double click takes the whole sentence. For a long passage, click its first word, then its last one with Shift held.":
    "Um clique numa palavra reproduz a partir daí. Um clique numa passagem sem palavras marca-a. Um duplo clique toma a frase inteira. Para uma passagem longa, clique na primeira palavra e depois na última com Shift premido.",
  "Nothing highlighted": "Nada marcado", "Nothing struck": "Nada riscado", "Nothing is left": "Não resta nada",
  "Edit of %1": "Montagem de %1", "%1 passage": "%1 passagem", "%1 passages": "%1 passagens", "out of %1": "de %1",
  "%1 cut": "%1 corte", "%1 cuts": "%1 cortes", "%1 less out of %2": "%1 a menos de %2",
  "Without words": "Sem palavras", "Start": "Início", "End": "Fim", "without words": "sem palavras",
  "Export the edit": "Exportar a montagem", "Piece %1 of %2": "Passagem %1 de %2", "Joining": "Junção",
  "Taking the passages": "A recolher as passagens", "Reading the sound": "A ler o som", "Downloading the model that places the words (%1, once)… %2 %": "A descarregar o modelo que situa as palavras (%1, uma vez)… %2 %", "Placing the cuts on the words… %1 / %2": "A situar os cortes nas palavras… %1 / %2", "Cuts": "Cortes", "%1 placed between the words as the sound says them": "%1 situados entre as palavras tal como o som as diz", "on the word times of the transcription": "segundo os tempos das palavras da transcrição", "Encoding": "Codificação", "Exporting… %1 %": "A exportar… %1 %",
  "Done: %1 (%2). Beside it, the log of the cuts (.txt) and the edit list (.edl).": "Feito: %1 (%2). Ao lado, o registo dos cortes (.txt) e a lista de montagem (.edl).",
  "The edit could not be made: %1": "A montagem não pôde ser produzida: %1", "Cancelled.": "Cancelado.",
  "white on black / black on white": "branco sobre preto / preto sobre branco", "larger text": "texto maior", "smaller text": "texto menor",
  "remove": "retirar", "keep": "guardar", "sound": "som", "video": "vídeo",
  "LOG OF THE CUTS": "REGISTO DOS CORTES", "Original file": "Ficheiro original", "duration %1": "duração %1",
  "Edit produced": "Montagem produzida", "duration %1, on %2": "duração %1, em %2", "Setting": "Definição",
  "the marked text is removed, all the rest is kept": "o texto marcado é retirado, tudo o resto fica", "the marked text is kept": "o texto marcado fica",
  "Fade asked": "Fundido pedido", "(the sound fade never bites a word: it is shorter when the cut is tight)": "(o fundido do som nunca morde uma palavra: é mais curto quando o corte é apertado)",
  "Picture": "Imagem", "straight cuts": "cortes secos", "fade to black between two kept passages (%1), straight cut where something is removed": "fundido para preto entre duas passagens guardadas (%1), corte seco onde algo sai",
  "Pieces kept": "Passagens guardadas", "Removed in all": "Retirado no total", "Times are hours:minutes:seconds.thousandths.": "Os instantes estão em horas:minutos:segundos.milésimos.",
  "REMOVED": "RETIRADO", "(without words)": "(sem palavras)", "PIECE %1": "PASSAGEM %1", "in the original": "no original", "in the edit": "na montagem",
  "fade in %1, fade out %2": "entrada %1, saída %2", "fade in": "entrada em fundido", "straight in": "entrada seca",
  "fade out to black": "saída em fundido para preto", "straight out": "saída seca", "straight in and out": "entrada e saída secas", "text": "texto",
  "[%1 without words]": "[%1 sem palavras]", "Shortcuts: Space play/pause · ← → 5 s · S highlight · G erase · Ctrl+Z undo · Ctrl+Y redo · Ctrl+T ink · Ctrl+= Ctrl+- text size":
    "Atalhos: Espaço reproduzir/pausa · ← → 5 s · S marcador · G borracha · Ctrl+Z anular · Ctrl+Y refazer · Ctrl+T tinta · Ctrl+= Ctrl+- tamanho do texto",
  "The sound of this file cannot be played here, the text still works and the export too.": "O som deste ficheiro não pode ser reproduzido aqui; o texto e a exportação funcionam na mesma.",
  "subtitles": "legendas", "transcription": "transcrição",
 },
 "ru": {
  "Cancel": "Отмена",
  "Choose a video or a recording, or give the address of a video online. The text appears, you highlight what you keep, or what you remove, and the edit is made for you.": "Выберите видео или запись, или укажите адрес видео в сети. Появится текст, вы выделяете то, что оставить, или то, что убрать, и монтаж делается сам.",
  "File location, or address of a video (YouTube, X…)": "Расположение файла или адрес видео (YouTube, X…)",
  "Browse…": "Обзор…",
  "Open": "Открыть",
  "Spoken language": "Язык речи",
  "Resume": "Продолжить",
  "Give a file or an address.": "Укажите файл или адрес.",
  "Video": "Видео",
  "Recording": "Запись",
  "I highlight": "Я выделяю",
  "what I keep": "то, что оставляю",
  "what I cut": "то, что убираю",
  "Highlighter": "Маркер",
  "Eraser": "Ластик",
  "Strike out": "Зачеркнуть",
  "Strikes out a word or a passage inside what you keep": "Зачёркивает слово или отрывок внутри того, что остаётся",
  "To take a word or a passage out of what you keep, strike it out with the other pen.": "Чтобы убрать слово или отрывок из того, что остаётся, зачеркните его другим маркером.",
  "Undo": "Отменить",
  "Redo": "Вернуть",
  "Another file": "Другой файл",
  "Text": "Текст",
  "Read": "Читать",
  "Edit": "Монтаж",
  "▶ Watch the edit": "▶ Смотреть монтаж",
  "▶ Listen to the edit": "▶ Слушать монтаж",
  "■ Stop": "■ Стоп",
  "Clear all": "Очистить всё",
  "Strike the silence": "Вычеркнуть тишину",
  "Strike the %1 silences": "Вычеркнуть паузы (%1)",
  "Produce": "Создать",
  "Between two kept passages": "Между двумя оставленными отрывками",
  "Straight cut": "Резкая склейка",
  "Fade to black": "Затемнение",
  "Fade": "Затухание",
  "What is removed (struck out or cut) always stays a straight cut.": "Убранное (зачёркнутое или вырезанное) всегда остаётся резкой склейкой.",
  "None": "Нет",
  "Brief (0.2 s)": "Короткое (0,2 с)",
  "Normal (0.5 s)": "Обычное (0,5 с)",
  "Slow (1 s)": "Медленное (1 с)",
  "Very slow (1.5 s)": "Очень медленное (1,5 с)",
  "A video (MP4)": "Видео (MP4)",
  "The sound alone (%1)": "Только звук (%1)",
  "Produce the edit": "Создать монтаж",
  "Stop": "Стоп",
  "Edit finished": "Монтаж готов",
  "Watch": "Смотреть",
  "Listen": "Слушать",
  "Open the folder": "Открыть папку",
  "Close": "Закрыть",
  "The transcription failed.": "Расшифровка не удалась.",
  "Start the transcription again": "Начать расшифровку заново",
  "Open subtitles…": "Открыть субтитры…",
  "Transcribe again…": "Расшифровать заново…",
  "Transcribe": "Расшифровать",
  "Save the text…": "Сохранить текст…",
  "Installing the transcription (faster-whisper, once, about 300 MB)…": "Установка расшифровки (faster-whisper, один раз, около 300 МБ)…",
  "The transcription could not be installed: %1": "Не удалось установить расшифровку: %1",
  "Shortcuts: Space play/pause · ← → 5 s · S highlighter · G eraser · Ctrl+Z undo · Ctrl+R read · Ctrl+= Ctrl+- text size · Ctrl+O file · Ctrl+L address": "Клавиши: Пробел воспроизведение/пауза · ← → 5 с · S маркер · G ластик · Ctrl+Z отменить · Ctrl+R читать · Ctrl+= Ctrl+- размер текста · Ctrl+O файл · Ctrl+L адрес",
  "Transcribing…": "Идёт расшифровка…",
  "Beside it: the log of the cuts (.txt) and the edit list (.edl).": "Рядом: журнал склеек (.txt) и монтажный лист (.edl).",
  "Looking for the words in the sound…": "Поиск слов в звуке…",
  "auto": "авто",
  "address…": "адрес…",
  "Open an address": "Открыть адрес",
  "The address of a video (YouTube, X…). It is fetched here, with its subtitles when the site has them.": "Адрес видео (YouTube, X…). Оно загружается сюда вместе с субтитрами, если они есть на сайте.",
  "Fetching yt-dlp (once)…": "Загрузка yt-dlp (один раз)…",
  "Updating yt-dlp…": "Обновление yt-dlp…",
  "Downloading…": "Загрузка…",
  "Downloading… %1 %": "Загрузка… %1 %",
  "Joining the picture and the sound…": "Объединение изображения и звука…",
  "The download failed: %1": "Загрузка не удалась: %1",
  "no video in the answer": "в ответе нет видео",
  "yt-dlp could not be fetched (no network?): %1": "Не удалось загрузить yt-dlp (нет сети?): %1",
  "Downloaded: %1": "Загружено: %1",
  "Ctrl+L address": "Ctrl+L адрес",
  "read": "читать",
  "edit": "монтаж",
  "save the text…": "сохранить текст…",
  "copy the text": "копировать текст",
  "Save the text": "Сохранить текст",
  "Text (*.txt)": "Текст (*.txt)",
  "Text saved: %1": "Текст сохранён: %1",
  "Text copied.": "Текст скопирован.",
  "speed": "скорость",
  "open…": "открыть…", "subtitles…": "субтитры…", "transcribe": "расшифровать", "stop": "стоп",
  "highlight": "маркер", "erase": "ластик", "I highlight what I keep": "выделяю то, что остаётся",
  "I highlight what I cut": "выделяю то, что вырезаю", "fade": "затухание", "s": "с", "none": "нет",
  "fade the picture to black": "затемнять изображение", "export…": "экспорт…", "preview the edit": "прослушать монтаж",
  "stop the preview": "остановить прослушивание", "undo": "отменить", "redo": "вернуть", "language": "язык", "model": "модель",
  "Open a video or a recording": "Открыть видео или запись",
  "Video and audio files": "Видео- и аудиофайлы", "Subtitles (*.srt)": "Субтитры (*.srt)",
  "Open the subtitles of this file": "Открыть субтитры этого файла",
  "Drop a video, a recording or a link here, or press Ctrl+O / Ctrl+L.": "Перетащите сюда видео, запись или ссылку, или нажмите Ctrl+O / Ctrl+L.",
  "Reading the file…": "Чтение файла…", "Extracting the sound…": "Извлечение звука…",
  "Loading the model %1 (downloaded once)…": "Загрузка модели %1 (скачивается один раз)…",
  "Transcribing… %1 %": "Расшифровка… %1 %", "Text ready: %1 words": "Текст готов: %1 слов",
  "Text read from the subtitles: %1 words": "Текст взят из субтитров: %1 слов",
  "The transcription needs faster-whisper: pip install faster-whisper — or open a subtitle file.": "Для расшифровки нужен faster-whisper: pip install faster-whisper — или откройте файл субтитров.",
  "ffmpeg was not found. Install it (ffmpeg.org) and start again.": "ffmpeg не найден. Установите его (ffmpeg.org) и запустите снова.",
  "This file cannot be read.": "Этот файл не читается.", "No speech was found in this file.": "В этом файле нет речи.",
  "No subtitle in this file.": "В этом файле нет субтитров.",
  "Drag over the text to highlight what you keep.": "Проведите по тексту, чтобы выделить то, что остаётся.",
  "Drag over the text to strike what you remove: the edit keeps all the rest.": "Проведите по тексту, чтобы зачеркнуть то, что вырезается: остальное остаётся.",
  "A click on a word plays from there. A click on a passage without words marks it. A double click takes the whole sentence. For a long passage, click its first word, then its last one with Shift held.":
    "Клик по слову запускает воспроизведение с этого места. Клик по отрезку без слов отмечает его. Двойной клик берёт всё предложение. Для длинного отрезка кликните первое слово, затем последнее с зажатым Shift.",
  "Nothing highlighted": "Ничего не выделено", "Nothing struck": "Ничего не зачёркнуто", "Nothing is left": "Ничего не остаётся",
  "Edit of %1": "Монтаж %1", "%1 passage": "%1 отрезок", "%1 passages": "отрезков: %1", "out of %1": "из %1",
  "%1 cut": "%1 вырезка", "%1 cuts": "вырезок: %1", "%1 less out of %2": "минус %1 из %2",
  "Without words": "Без слов", "Start": "Начало", "End": "Конец", "without words": "без слов",
  "Export the edit": "Экспортировать монтаж", "Piece %1 of %2": "Отрезок %1 из %2", "Joining": "Сборка",
  "Taking the passages": "Извлечение отрезков", "Reading the sound": "Чтение звука", "Downloading the model that places the words (%1, once)… %2 %": "Загрузка модели, размещающей слова (%1, один раз)… %2 %", "Placing the cuts on the words… %1 / %2": "Размещение склеек по словам… %1 / %2", "Cuts": "Склейки", "%1 placed between the words as the sound says them": "%1 размещены между словами так, как их произносит звук", "on the word times of the transcription": "по временам слов расшифровки", "Encoding": "Кодирование", "Exporting… %1 %": "Экспорт… %1 %",
  "Done: %1 (%2). Beside it, the log of the cuts (.txt) and the edit list (.edl).": "Готово: %1 (%2). Рядом журнал вырезок (.txt) и монтажный лист (.edl).",
  "The edit could not be made: %1": "Монтаж не удался: %1", "Cancelled.": "Отменено.",
  "white on black / black on white": "белым по чёрному / чёрным по белому", "larger text": "крупнее", "smaller text": "мельче",
  "remove": "убрать", "keep": "оставить", "sound": "звук", "video": "видео",
  "LOG OF THE CUTS": "ЖУРНАЛ ВЫРЕЗОК", "Original file": "Исходный файл", "duration %1": "длительность %1",
  "Edit produced": "Готовый монтаж", "duration %1, on %2": "длительность %1, %2", "Setting": "Настройка",
  "the marked text is removed, all the rest is kept": "отмеченный текст вырезан, остальное оставлено", "the marked text is kept": "отмеченный текст оставлен",
  "Fade asked": "Запрошенное затухание", "(the sound fade never bites a word: it is shorter when the cut is tight)": "(затухание звука никогда не задевает слово: оно короче при тесной вырезке)",
  "Picture": "Изображение", "straight cuts": "резкие склейки", "fade to black between two kept passages (%1), straight cut where something is removed": "затемнение между двумя оставленными отрывками (%1), резкая склейка там, где что-то убрано",
  "Pieces kept": "Оставленных отрезков", "Removed in all": "Вырезано всего", "Times are hours:minutes:seconds.thousandths.": "Время в часах:минутах:секундах.тысячных.",
  "REMOVED": "ВЫРЕЗАНО", "(without words)": "(без слов)", "PIECE %1": "ОТРЕЗОК %1", "in the original": "в оригинале", "in the edit": "в монтаже",
  "fade in %1, fade out %2": "нарастание %1, затухание %2", "fade in": "вход с нарастанием", "straight in": "резкий вход",
  "fade out to black": "выход с затемнением", "straight out": "резкий выход", "straight in and out": "резкие вход и выход", "text": "текст",
  "[%1 without words]": "[%1 без слов]", "Shortcuts: Space play/pause · ← → 5 s · S highlight · G erase · Ctrl+Z undo · Ctrl+Y redo · Ctrl+T ink · Ctrl+= Ctrl+- text size":
    "Клавиши: Пробел пуск/пауза · ← → 5 с · S маркер · G ластик · Ctrl+Z отменить · Ctrl+Y вернуть · Ctrl+T цвет · Ctrl+= Ctrl+- размер текста",
  "The sound of this file cannot be played here, the text still works and the export too.": "Звук этого файла здесь не воспроизводится; текст и экспорт всё равно работают.",
  "subtitles": "субтитры", "transcription": "расшифровка",
 },
}

# The strings of 1.3.0: translation, subtitles, project files
_TR_MORE = {
 "fr": {
  "Translate…": "Traduire…", "Translation": "Traduction", "Original": "Original", "From": "De", "Into": "Vers",
  "Translation by": "Traduction par", "On this computer (Ollama)": "Sur cet ordinateur (Ollama)", "Claude (API)": "Claude (API)",
  "Ollama model": "Modèle Ollama",
  "Context for the translator: names, subject, register (optional)": "Contexte pour le traducteur : noms, sujet, registre (facultatif)",
  "Proofreading pass (a second reading by the model)": "Passe de relecture (une seconde lecture par le modèle)",
  "Translating into %1…": "Traduction en %1…", "The translation failed: %1": "La traduction a échoué : %1",
  "Translated: %1 words": "Traduit : %1 mots", "The translation came back empty.": "La traduction est revenue vide.",
  "The traduction toolkit does the translation (traduire.py). It was not found: give its folder, or install it from %1.":
    "La traduction est faite par le traduction toolkit (traduire.py). Il n'a pas été trouvé : indiquez son dossier, ou installez-le depuis %1.",
  "Folder of the traduction toolkit": "Dossier du traduction toolkit", "traduire.py is not in this folder.": "traduire.py n'est pas dans ce dossier.",
  "Same as the source language.": "C'est la langue d'origine.",
  "ANTHROPIC_API_KEY is not set.": "ANTHROPIC_API_KEY n'est pas définie.", "Ollama does not answer at %1.": "Ollama ne répond pas à %1.",
  "Analysing the text…": "Analyse du texte…", "Translating…": "Traduction…", "Translating… %1 of %2": "Traduction… %1 sur %2",
  "Proofreading…": "Relecture…", "Checking the consistency…": "Vérification de la cohérence…", "Checking the glossary…": "Vérification du glossaire…",
  "Save the subtitles…": "Enregistrer les sous-titres…", "Save the subtitles": "Enregistrer les sous-titres",
  "Subtitles saved: %1": "Sous-titres enregistrés : %1", "Making the subtitles…": "Préparation des sous-titres…",
  "Subtitles": "Sous-titres", "In the picture: %1": "Dans l'image : %1",
  "Subtitle files beside the edit (.srt)": "Fichiers de sous-titres à côté du montage (.srt)",
  "Project": "Projet", "Save the project": "Enregistrer le projet", "Save the project…": "Enregistrer le projet…",
  "Save the project as…": "Enregistrer le projet sous…", "Open a project…": "Ouvrir un projet…", "Open a project": "Ouvrir un projet",
  "Project (*.rve.json)": "Projet (*.rve.json)", "Project saved: %1": "Projet enregistré : %1",
  "The file of this project was not found: %1": "Le fichier de ce projet est introuvable : %1", "This is not a project file.": "Ce n'est pas un fichier de projet.",
  "Beside it: the log of the cuts (.txt), the edit list (.edl) and the subtitles (.srt).": "À côté : le journal des coupes (.txt), la liste de montage (.edl) et les sous-titres (.srt).",
 },
 "de": {
  "Translate…": "Übersetzen…", "Translation": "Übersetzung", "Original": "Original", "From": "Von", "Into": "Nach",
  "Translation by": "Übersetzung durch", "On this computer (Ollama)": "Auf diesem Rechner (Ollama)", "Claude (API)": "Claude (API)",
  "Ollama model": "Ollama-Modell",
  "Context for the translator: names, subject, register (optional)": "Kontext für den Übersetzer: Namen, Thema, Register (optional)",
  "Proofreading pass (a second reading by the model)": "Korrekturdurchgang (ein zweites Lesen durch das Modell)",
  "Translating into %1…": "Übersetzung nach %1…", "The translation failed: %1": "Die Übersetzung ist fehlgeschlagen: %1",
  "Translated: %1 words": "Übersetzt: %1 Wörter", "The translation came back empty.": "Die Übersetzung kam leer zurück.",
  "The traduction toolkit does the translation (traduire.py). It was not found: give its folder, or install it from %1.":
    "Die Übersetzung macht das traduction toolkit (traduire.py). Es wurde nicht gefunden: geben Sie seinen Ordner an, oder installieren Sie es von %1.",
  "Folder of the traduction toolkit": "Ordner des traduction toolkit", "traduire.py is not in this folder.": "traduire.py liegt nicht in diesem Ordner.",
  "Same as the source language.": "Das ist die Ausgangssprache.",
  "ANTHROPIC_API_KEY is not set.": "ANTHROPIC_API_KEY ist nicht gesetzt.", "Ollama does not answer at %1.": "Ollama antwortet nicht unter %1.",
  "Analysing the text…": "Der Text wird analysiert…", "Translating…": "Übersetzung…", "Translating… %1 of %2": "Übersetzung… %1 von %2",
  "Proofreading…": "Korrekturlesen…", "Checking the consistency…": "Prüfung der Einheitlichkeit…", "Checking the glossary…": "Prüfung des Glossars…",
  "Save the subtitles…": "Untertitel speichern…", "Save the subtitles": "Untertitel speichern",
  "Subtitles saved: %1": "Untertitel gespeichert: %1", "Making the subtitles…": "Untertitel werden erstellt…",
  "Subtitles": "Untertitel", "In the picture: %1": "Im Bild: %1",
  "Subtitle files beside the edit (.srt)": "Untertiteldateien neben dem Schnitt (.srt)",
  "Project": "Projekt", "Save the project": "Projekt speichern", "Save the project…": "Projekt speichern…",
  "Save the project as…": "Projekt speichern unter…", "Open a project…": "Ein Projekt öffnen…", "Open a project": "Ein Projekt öffnen",
  "Project (*.rve.json)": "Projekt (*.rve.json)", "Project saved: %1": "Projekt gespeichert: %1",
  "The file of this project was not found: %1": "Die Datei dieses Projekts wurde nicht gefunden: %1", "This is not a project file.": "Das ist keine Projektdatei.",
  "Beside it: the log of the cuts (.txt), the edit list (.edl) and the subtitles (.srt).": "Daneben: das Protokoll der Schnitte (.txt), die Schnittliste (.edl) und die Untertitel (.srt).",
 },
 "es": {
  "Translate…": "Traducir…", "Translation": "Traducción", "Original": "Original", "From": "De", "Into": "A",
  "Translation by": "Traducción por", "On this computer (Ollama)": "En este ordenador (Ollama)", "Claude (API)": "Claude (API)",
  "Ollama model": "Modelo Ollama",
  "Context for the translator: names, subject, register (optional)": "Contexto para el traductor: nombres, tema, registro (opcional)",
  "Proofreading pass (a second reading by the model)": "Pasada de relectura (una segunda lectura por el modelo)",
  "Translating into %1…": "Traduciendo al %1…", "The translation failed: %1": "La traducción ha fallado: %1",
  "Translated: %1 words": "Traducido: %1 palabras", "The translation came back empty.": "La traducción ha vuelto vacía.",
  "The traduction toolkit does the translation (traduire.py). It was not found: give its folder, or install it from %1.":
    "La traducción la hace el traduction toolkit (traduire.py). No se ha encontrado: indique su carpeta, o instálelo desde %1.",
  "Folder of the traduction toolkit": "Carpeta del traduction toolkit", "traduire.py is not in this folder.": "traduire.py no está en esta carpeta.",
  "Same as the source language.": "Es la lengua de origen.",
  "ANTHROPIC_API_KEY is not set.": "ANTHROPIC_API_KEY no está definida.", "Ollama does not answer at %1.": "Ollama no responde en %1.",
  "Analysing the text…": "Analizando el texto…", "Translating…": "Traduciendo…", "Translating… %1 of %2": "Traduciendo… %1 de %2",
  "Proofreading…": "Relectura…", "Checking the consistency…": "Comprobando la coherencia…", "Checking the glossary…": "Comprobando el glosario…",
  "Save the subtitles…": "Guardar los subtítulos…", "Save the subtitles": "Guardar los subtítulos",
  "Subtitles saved: %1": "Subtítulos guardados: %1", "Making the subtitles…": "Preparando los subtítulos…",
  "Subtitles": "Subtítulos", "In the picture: %1": "En la imagen: %1",
  "Subtitle files beside the edit (.srt)": "Archivos de subtítulos junto al montaje (.srt)",
  "Project": "Proyecto", "Save the project": "Guardar el proyecto", "Save the project…": "Guardar el proyecto…",
  "Save the project as…": "Guardar el proyecto como…", "Open a project…": "Abrir un proyecto…", "Open a project": "Abrir un proyecto",
  "Project (*.rve.json)": "Proyecto (*.rve.json)", "Project saved: %1": "Proyecto guardado: %1",
  "The file of this project was not found: %1": "No se encuentra el archivo de este proyecto: %1", "This is not a project file.": "Esto no es un archivo de proyecto.",
  "Beside it: the log of the cuts (.txt), the edit list (.edl) and the subtitles (.srt).": "Al lado: el registro de los cortes (.txt), la lista de montaje (.edl) y los subtítulos (.srt).",
 },
 "pt": {
  "Translate…": "Traduzir…", "Translation": "Tradução", "Original": "Original", "From": "De", "Into": "Para",
  "Translation by": "Tradução por", "On this computer (Ollama)": "Neste computador (Ollama)", "Claude (API)": "Claude (API)",
  "Ollama model": "Modelo Ollama",
  "Context for the translator: names, subject, register (optional)": "Contexto para o tradutor: nomes, assunto, registo (opcional)",
  "Proofreading pass (a second reading by the model)": "Passagem de revisão (uma segunda leitura pelo modelo)",
  "Translating into %1…": "A traduzir para %1…", "The translation failed: %1": "A tradução falhou: %1",
  "Translated: %1 words": "Traduzido: %1 palavras", "The translation came back empty.": "A tradução voltou vazia.",
  "The traduction toolkit does the translation (traduire.py). It was not found: give its folder, or install it from %1.":
    "A tradução é feita pelo traduction toolkit (traduire.py). Não foi encontrado: indique a sua pasta, ou instale-o a partir de %1.",
  "Folder of the traduction toolkit": "Pasta do traduction toolkit", "traduire.py is not in this folder.": "traduire.py não está nesta pasta.",
  "Same as the source language.": "É a língua de origem.",
  "ANTHROPIC_API_KEY is not set.": "ANTHROPIC_API_KEY não está definida.", "Ollama does not answer at %1.": "Ollama não responde em %1.",
  "Analysing the text…": "A analisar o texto…", "Translating…": "A traduzir…", "Translating… %1 of %2": "A traduzir… %1 de %2",
  "Proofreading…": "Revisão…", "Checking the consistency…": "A verificar a coerência…", "Checking the glossary…": "A verificar o glossário…",
  "Save the subtitles…": "Guardar as legendas…", "Save the subtitles": "Guardar as legendas",
  "Subtitles saved: %1": "Legendas guardadas: %1", "Making the subtitles…": "A preparar as legendas…",
  "Subtitles": "Legendas", "In the picture: %1": "Na imagem: %1",
  "Subtitle files beside the edit (.srt)": "Ficheiros de legendas ao lado da montagem (.srt)",
  "Project": "Projeto", "Save the project": "Guardar o projeto", "Save the project…": "Guardar o projeto…",
  "Save the project as…": "Guardar o projeto como…", "Open a project…": "Abrir um projeto…", "Open a project": "Abrir um projeto",
  "Project (*.rve.json)": "Projeto (*.rve.json)", "Project saved: %1": "Projeto guardado: %1",
  "The file of this project was not found: %1": "O ficheiro deste projeto não foi encontrado: %1", "This is not a project file.": "Isto não é um ficheiro de projeto.",
  "Beside it: the log of the cuts (.txt), the edit list (.edl) and the subtitles (.srt).": "Ao lado: o registo dos cortes (.txt), a lista de montagem (.edl) e as legendas (.srt).",
 },
 "ru": {
  "Translate…": "Перевести…", "Translation": "Перевод", "Original": "Оригинал", "From": "С", "Into": "На",
  "Translation by": "Переводчик", "On this computer (Ollama)": "На этом компьютере (Ollama)", "Claude (API)": "Claude (API)",
  "Ollama model": "Модель Ollama",
  "Context for the translator: names, subject, register (optional)": "Контекст для переводчика: имена, тема, стиль (необязательно)",
  "Proofreading pass (a second reading by the model)": "Проход вычитки (второе чтение моделью)",
  "Translating into %1…": "Перевод на %1…", "The translation failed: %1": "Перевод не удался: %1",
  "Translated: %1 words": "Переведено: %1 слов", "The translation came back empty.": "Перевод вернулся пустым.",
  "The traduction toolkit does the translation (traduire.py). It was not found: give its folder, or install it from %1.":
    "Перевод выполняет traduction toolkit (traduire.py). Он не найден: укажите его папку или установите с %1.",
  "Folder of the traduction toolkit": "Папка traduction toolkit", "traduire.py is not in this folder.": "В этой папке нет traduire.py.",
  "Same as the source language.": "Это язык оригинала.",
  "ANTHROPIC_API_KEY is not set.": "ANTHROPIC_API_KEY не задан.", "Ollama does not answer at %1.": "Ollama не отвечает по адресу %1.",
  "Analysing the text…": "Анализ текста…", "Translating…": "Перевод…", "Translating… %1 of %2": "Перевод… %1 из %2",
  "Proofreading…": "Вычитка…", "Checking the consistency…": "Проверка согласованности…", "Checking the glossary…": "Проверка глоссария…",
  "Save the subtitles…": "Сохранить субтитры…", "Save the subtitles": "Сохранить субтитры",
  "Subtitles saved: %1": "Субтитры сохранены: %1", "Making the subtitles…": "Подготовка субтитров…",
  "Subtitles": "Субтитры", "In the picture: %1": "В кадре: %1",
  "Subtitle files beside the edit (.srt)": "Файлы субтитров рядом с монтажом (.srt)",
  "Project": "Проект", "Save the project": "Сохранить проект", "Save the project…": "Сохранить проект…",
  "Save the project as…": "Сохранить проект как…", "Open a project…": "Открыть проект…", "Open a project": "Открыть проект",
  "Project (*.rve.json)": "Проект (*.rve.json)", "Project saved: %1": "Проект сохранён: %1",
  "The file of this project was not found: %1": "Файл этого проекта не найден: %1", "This is not a project file.": "Это не файл проекта.",
  "Beside it: the log of the cuts (.txt), the edit list (.edl) and the subtitles (.srt).": "Рядом: журнал склеек (.txt), монтажный лист (.edl) и субтитры (.srt).",
 },
}
for _code, _more in _TR_MORE.items():
    _TR.setdefault(_code, {}).update(_more)

# The strings of 1.4.0: the subtitle editor
_TR_SUBS = {
 "fr": {
  "Re-cut from the text": "Redécouper depuis le texte",
  "The subtitles were edited by hand. Cut them again from the text and lose these changes?":
    "Les sous-titres ont été retouchés à la main. Les redécouper depuis le texte et perdre ces retouches ?",
  "Shorten what reads too fast…": "Raccourcir ce qui se lit trop vite…", "Shorten": "Raccourcir",
  "The model rereads these subtitles and shortens the ones that read too fast, with the proofreading pass of traduire.py.":
    "Le modèle relit ces sous-titres et raccourcit ceux qui se lisent trop vite, avec la passe de relecture de traduire.py.",
  "The subtitles that read too fast (%1)": "Les sous-titres qui se lisent trop vite (%1)", "The selected subtitles (%1)": "Les sous-titres sélectionnés (%1)",
  "All the subtitles (%1)": "Tous les sous-titres (%1)", "Proofreading by": "Relecture par", "Nothing to shorten.": "Rien à raccourcir.",
  "Proofreading… %1 of %2": "Relecture… %1 sur %2", "Shortened: %1 subtitles": "Raccourcis : %1 sous-titres",
  "The model changed nothing.": "Le modèle n'a rien changé.", "The shortening failed: %1": "Le raccourcissement a échoué : %1",
  "Split": "Scinder", "Merge with the next": "Fusionner avec le suivant", "Delete": "Supprimer",
  "Start": "Début", "End": "Fin", "Text": "Texte", "here": "ici", "Start here": "Début ici", "End here": "Fin ici",
  "Too fast: %1 characters a second (the limit is %2)": "Trop rapide : %1 caractères par seconde (la limite est %2)",
  "A line of %1 characters (the limit is %2)": "Une ligne de %1 caractères (la limite est %2)", "%1 lines": "%1 lignes",
  "Longer than %1 s": "Plus long que %1 s", "Shorter than %1 s": "Plus court que %1 s", "Overlaps the next subtitle": "Chevauche le sous-titre suivant",
  "%1 subtitles": "%1 sous-titres", "edited by hand": "retouchés à la main",
  "Enter splits the subtitle at the cursor, Shift+Enter breaks the line, Tab goes to the next one. A click on a subtitle plays from there; the buttons move its edges by a tenth of a second, or to the instant being played.":
    "Entrée scinde le sous-titre au curseur, Maj+Entrée passe à la ligne, Tab passe au suivant. Un clic sur un sous-titre lit à partir de là ; les boutons déplacent ses bords d'un dixième de seconde, ou à l'instant en cours de lecture.",
  "Fast: %1 characters a second (comfortable up to %2)": "Rapide : %1 caractères par seconde (confortable jusqu'à %2)",
  "characters a second": "caractères par seconde",
  "Analysis of the content (names, glossary) by Claude rather than the local model": "Analyse du contenu (noms, glossaire) par Claude plutôt que par le modèle local",
 },
 "de": {
  "Re-cut from the text": "Aus dem Text neu schneiden",
  "The subtitles were edited by hand. Cut them again from the text and lose these changes?":
    "Die Untertitel wurden von Hand bearbeitet. Aus dem Text neu schneiden und diese Änderungen verlieren?",
  "Shorten what reads too fast…": "Kürzen, was zu schnell zu lesen ist…", "Shorten": "Kürzen",
  "The model rereads these subtitles and shortens the ones that read too fast, with the proofreading pass of traduire.py.":
    "Das Modell liest diese Untertitel erneut und kürzt die zu schnellen, mit dem Korrekturdurchgang von traduire.py.",
  "The subtitles that read too fast (%1)": "Die zu schnellen Untertitel (%1)", "The selected subtitles (%1)": "Die ausgewählten Untertitel (%1)",
  "All the subtitles (%1)": "Alle Untertitel (%1)", "Proofreading by": "Korrektur durch", "Nothing to shorten.": "Nichts zu kürzen.",
  "Proofreading… %1 of %2": "Korrektur… %1 von %2", "Shortened: %1 subtitles": "Gekürzt: %1 Untertitel",
  "The model changed nothing.": "Das Modell hat nichts geändert.", "The shortening failed: %1": "Das Kürzen ist fehlgeschlagen: %1",
  "Split": "Teilen", "Merge with the next": "Mit dem nächsten verbinden", "Delete": "Löschen",
  "Start": "Anfang", "End": "Ende", "Text": "Text", "here": "hier", "Start here": "Anfang hier", "End here": "Ende hier",
  "Too fast: %1 characters a second (the limit is %2)": "Zu schnell: %1 Zeichen pro Sekunde (Grenze %2)",
  "A line of %1 characters (the limit is %2)": "Eine Zeile mit %1 Zeichen (Grenze %2)", "%1 lines": "%1 Zeilen",
  "Longer than %1 s": "Länger als %1 s", "Shorter than %1 s": "Kürzer als %1 s", "Overlaps the next subtitle": "Überschneidet den nächsten Untertitel",
  "%1 subtitles": "%1 Untertitel", "edited by hand": "von Hand bearbeitet",
  "Enter splits the subtitle at the cursor, Shift+Enter breaks the line, Tab goes to the next one. A click on a subtitle plays from there; the buttons move its edges by a tenth of a second, or to the instant being played.":
    "Eingabe teilt den Untertitel am Cursor, Umschalt+Eingabe bricht die Zeile um, Tab geht zum nächsten. Ein Klick auf einen Untertitel spielt von dort; die Knöpfe verschieben seine Ränder um eine Zehntelsekunde oder auf den gerade gespielten Augenblick.",
  "Fast: %1 characters a second (comfortable up to %2)": "Schnell: %1 Zeichen pro Sekunde (bequem bis %2)",
  "characters a second": "Zeichen pro Sekunde",
  "Analysis of the content (names, glossary) by Claude rather than the local model": "Analyse des Inhalts (Namen, Glossar) durch Claude statt durch das lokale Modell",
 },
 "es": {
  "Re-cut from the text": "Volver a cortar desde el texto",
  "The subtitles were edited by hand. Cut them again from the text and lose these changes?":
    "Los subtítulos fueron retocados a mano. ¿Volver a cortarlos desde el texto y perder esos retoques?",
  "Shorten what reads too fast…": "Acortar lo que se lee demasiado rápido…", "Shorten": "Acortar",
  "The model rereads these subtitles and shortens the ones that read too fast, with the proofreading pass of traduire.py.":
    "El modelo relee estos subtítulos y acorta los que se leen demasiado rápido, con la pasada de revisión de traduire.py.",
  "The subtitles that read too fast (%1)": "Los subtítulos que se leen demasiado rápido (%1)", "The selected subtitles (%1)": "Los subtítulos seleccionados (%1)",
  "All the subtitles (%1)": "Todos los subtítulos (%1)", "Proofreading by": "Revisión por", "Nothing to shorten.": "Nada que acortar.",
  "Proofreading… %1 of %2": "Revisión… %1 de %2", "Shortened: %1 subtitles": "Acortados: %1 subtítulos",
  "The model changed nothing.": "El modelo no cambió nada.", "The shortening failed: %1": "El acortamiento falló: %1",
  "Split": "Dividir", "Merge with the next": "Unir con el siguiente", "Delete": "Eliminar",
  "Start": "Inicio", "End": "Fin", "Text": "Texto", "here": "aquí", "Start here": "Inicio aquí", "End here": "Fin aquí",
  "Too fast: %1 characters a second (the limit is %2)": "Demasiado rápido: %1 caracteres por segundo (el límite es %2)",
  "A line of %1 characters (the limit is %2)": "Una línea de %1 caracteres (el límite es %2)", "%1 lines": "%1 líneas",
  "Longer than %1 s": "Más largo que %1 s", "Shorter than %1 s": "Más corto que %1 s", "Overlaps the next subtitle": "Se solapa con el subtítulo siguiente",
  "%1 subtitles": "%1 subtítulos", "edited by hand": "retocados a mano",
  "Enter splits the subtitle at the cursor, Shift+Enter breaks the line, Tab goes to the next one. A click on a subtitle plays from there; the buttons move its edges by a tenth of a second, or to the instant being played.":
    "Intro divide el subtítulo en el cursor, Mayús+Intro salta de línea, Tab pasa al siguiente. Un clic en un subtítulo reproduce desde ahí; los botones mueven sus bordes una décima de segundo, o al instante que se está reproduciendo.",
  "Fast: %1 characters a second (comfortable up to %2)": "Rápido: %1 caracteres por segundo (cómodo hasta %2)",
  "characters a second": "caracteres por segundo",
  "Analysis of the content (names, glossary) by Claude rather than the local model": "Análisis del contenido (nombres, glosario) por Claude en lugar del modelo local",
 },
 "pt": {
  "Re-cut from the text": "Voltar a cortar a partir do texto",
  "The subtitles were edited by hand. Cut them again from the text and lose these changes?":
    "As legendas foram retocadas à mão. Voltar a cortá-las a partir do texto e perder esses retoques?",
  "Shorten what reads too fast…": "Encurtar o que se lê depressa demais…", "Shorten": "Encurtar",
  "The model rereads these subtitles and shortens the ones that read too fast, with the proofreading pass of traduire.py.":
    "O modelo relê estas legendas e encurta as que se leem depressa demais, com a passagem de revisão do traduire.py.",
  "The subtitles that read too fast (%1)": "As legendas que se leem depressa demais (%1)", "The selected subtitles (%1)": "As legendas selecionadas (%1)",
  "All the subtitles (%1)": "Todas as legendas (%1)", "Proofreading by": "Revisão por", "Nothing to shorten.": "Nada a encurtar.",
  "Proofreading… %1 of %2": "Revisão… %1 de %2", "Shortened: %1 subtitles": "Encurtadas: %1 legendas",
  "The model changed nothing.": "O modelo não mudou nada.", "The shortening failed: %1": "O encurtamento falhou: %1",
  "Split": "Dividir", "Merge with the next": "Juntar à seguinte", "Delete": "Apagar",
  "Start": "Início", "End": "Fim", "Text": "Texto", "here": "aqui", "Start here": "Início aqui", "End here": "Fim aqui",
  "Too fast: %1 characters a second (the limit is %2)": "Depressa demais: %1 caracteres por segundo (o limite é %2)",
  "A line of %1 characters (the limit is %2)": "Uma linha de %1 caracteres (o limite é %2)", "%1 lines": "%1 linhas",
  "Longer than %1 s": "Mais longa que %1 s", "Shorter than %1 s": "Mais curta que %1 s", "Overlaps the next subtitle": "Sobrepõe-se à legenda seguinte",
  "%1 subtitles": "%1 legendas", "edited by hand": "retocadas à mão",
  "Enter splits the subtitle at the cursor, Shift+Enter breaks the line, Tab goes to the next one. A click on a subtitle plays from there; the buttons move its edges by a tenth of a second, or to the instant being played.":
    "Enter divide a legenda no cursor, Shift+Enter muda de linha, Tab passa à seguinte. Um clique numa legenda reproduz a partir daí; os botões movem os seus limites um décimo de segundo, ou para o instante em reprodução.",
  "Fast: %1 characters a second (comfortable up to %2)": "Rápido: %1 caracteres por segundo (confortável até %2)",
  "characters a second": "caracteres por segundo",
  "Analysis of the content (names, glossary) by Claude rather than the local model": "Análise do conteúdo (nomes, glossário) pelo Claude em vez do modelo local",
 },
 "ru": {
  "Re-cut from the text": "Нарезать заново из текста",
  "The subtitles were edited by hand. Cut them again from the text and lose these changes?":
    "Субтитры правились вручную. Нарезать их заново из текста и потерять эти правки?",
  "Shorten what reads too fast…": "Сократить то, что читается слишком быстро…", "Shorten": "Сократить",
  "The model rereads these subtitles and shortens the ones that read too fast, with the proofreading pass of traduire.py.":
    "Модель перечитывает эти субтитры и сокращает те, что читаются слишком быстро, проходом вычитки traduire.py.",
  "The subtitles that read too fast (%1)": "Субтитры, которые читаются слишком быстро (%1)", "The selected subtitles (%1)": "Выделенные субтитры (%1)",
  "All the subtitles (%1)": "Все субтитры (%1)", "Proofreading by": "Вычитка", "Nothing to shorten.": "Нечего сокращать.",
  "Proofreading… %1 of %2": "Вычитка… %1 из %2", "Shortened: %1 subtitles": "Сокращено: %1 субтитров",
  "The model changed nothing.": "Модель ничего не изменила.", "The shortening failed: %1": "Сокращение не удалось: %1",
  "Split": "Разделить", "Merge with the next": "Объединить со следующим", "Delete": "Удалить",
  "Start": "Начало", "End": "Конец", "Text": "Текст", "here": "здесь", "Start here": "Начало здесь", "End here": "Конец здесь",
  "Too fast: %1 characters a second (the limit is %2)": "Слишком быстро: %1 знаков в секунду (предел %2)",
  "A line of %1 characters (the limit is %2)": "Строка в %1 знаков (предел %2)", "%1 lines": "%1 строк",
  "Longer than %1 s": "Длиннее %1 с", "Shorter than %1 s": "Короче %1 с", "Overlaps the next subtitle": "Перекрывает следующий субтитр",
  "%1 subtitles": "%1 субтитров", "edited by hand": "правлены вручную",
  "Enter splits the subtitle at the cursor, Shift+Enter breaks the line, Tab goes to the next one. A click on a subtitle plays from there; the buttons move its edges by a tenth of a second, or to the instant being played.":
    "Enter делит субтитр по курсору, Shift+Enter переносит строку, Tab переходит к следующему. Щелчок по субтитру воспроизводит с этого места; кнопки сдвигают его границы на десятую секунды или к текущему моменту воспроизведения.",
  "Fast: %1 characters a second (comfortable up to %2)": "Быстро: %1 знаков в секунду (удобно до %2)",
  "characters a second": "знаков в секунду",
  "Analysis of the content (names, glossary) by Claude rather than the local model": "Анализ содержания (имена, глоссарий) делает Claude, а не локальная модель",
 },
}
for _code, _more in _TR_SUBS.items():
    _TR.setdefault(_code, {}).update(_more)

# The strings of 1.5.0: the square frame, the sound finished by finaliser.py
_TR_SOUND = {
 "fr": {
  "Sound": "Son", "As it is": "Tel quel", "Square (1:1), centred": "Carré (1:1), centré",
  "Improved: background noise, level": "Amélioré : bruit de fond, niveau",
  "finaliser.py of the traduction toolkit: mains hum and a steady background noise removed when there are some, the level brought to the norm. The length does not change.":
    "finaliser.py de la boîte à outils traduction : ronflette secteur et bruit de fond régulier retirés s'il y en a, niveau mis à la norme. La durée ne change pas.",
  "Improve the sound": "Améliorer le son", "Continue": "Continuer",
  "The traduction toolkit improves the sound (finaliser.py). It was not found: give its folder, or install it from %1.":
    "La boîte à outils traduction améliore le son (finaliser.py). Elle n'a pas été trouvée : indiquez son dossier, ou installez-la depuis %1.",
  "finaliser.py is not in this folder.": "finaliser.py n'est pas dans ce dossier.",
  "finaliser.py is not in the toolkit folder %1.": "finaliser.py n'est pas dans le dossier de la boîte à outils %1.",
  "the sound could not be improved (finaliser.py): %1": "le son n'a pas pu être amélioré (finaliser.py) : %1",
  "Sound: %1": "Son : %1", "Channels": "Canaux", "Hum and rumble": "Ronflette et grondements", "Analysis": "Analyse",
  "Background noise": "Bruit de fond", "Levelling": "Nivelage", "Level": "Niveau", "Fades": "Fondus", "Check": "Contrôle",
  "Frame": "Cadre", "square (1:1), the centre of the picture": "carré (1:1), le centre de l'image", "finished by finaliser.py": "finition par finaliser.py",
  "mains hum at %1 Hz removed": "ronflette secteur à %1 Hz retirée",
  "background noise reduced, by %1 dB at most": "bruit de fond réduit, de %1 dB au plus",
  "background noise reduced gently (the stronger cleaning harmed the voice)": "bruit de fond réduit doucement (le nettoyage plus fort abîmait la voix)",
  "background left as it is: cleaning it harmed the voice": "fond laissé tel quel : le nettoyer abîmait la voix",
  "background already clean (%1 dB under the voice)": "fond déjà propre (%1 dB sous la voix)",
  "background left as it is: music, not noise": "fond laissé tel quel : de la musique, pas un bruit",
  "background left as it is: it changes along the file": "fond laissé tel quel : il change au fil du fichier",
  "uneven voice levels evened out, slowly": "niveaux de voix inégaux égalisés, lentement",
  "level %1 dB": "niveau %1 dB", "%1 dB taken from the peaks alone": "%1 dB retirés aux seules crêtes",
  "voice quality %1 → %2 (DNSMOS, out of 5)": "qualité de la voix %1 → %2 (DNSMOS, sur 5)",
 },
 "de": {
  "Sound": "Ton", "As it is": "Wie er ist", "Square (1:1), centred": "Quadrat (1:1), zentriert",
  "Improved: background noise, level": "Verbessert: Hintergrundrauschen, Pegel",
  "finaliser.py of the traduction toolkit: mains hum and a steady background noise removed when there are some, the level brought to the norm. The length does not change.":
    "finaliser.py des traduction-Toolkits: Netzbrummen und ein gleichmäßiges Hintergrundrauschen werden entfernt, falls vorhanden, der Pegel auf die Norm gebracht. Die Länge ändert sich nicht.",
  "Improve the sound": "Ton verbessern", "Continue": "Weiter",
  "The traduction toolkit improves the sound (finaliser.py). It was not found: give its folder, or install it from %1.":
    "Das traduction-Toolkit verbessert den Ton (finaliser.py). Es wurde nicht gefunden: Geben Sie seinen Ordner an, oder installieren Sie es von %1.",
  "finaliser.py is not in this folder.": "finaliser.py ist nicht in diesem Ordner.",
  "finaliser.py is not in the toolkit folder %1.": "finaliser.py ist nicht im Toolkit-Ordner %1.",
  "the sound could not be improved (finaliser.py): %1": "der Ton konnte nicht verbessert werden (finaliser.py): %1",
  "Sound: %1": "Ton: %1", "Channels": "Kanäle", "Hum and rumble": "Brummen und Rumpeln", "Analysis": "Analyse",
  "Background noise": "Hintergrundrauschen", "Levelling": "Angleichen", "Level": "Pegel", "Fades": "Blenden", "Check": "Prüfung",
  "Frame": "Bildausschnitt", "square (1:1), the centre of the picture": "Quadrat (1:1), die Bildmitte", "finished by finaliser.py": "Nachbearbeitung durch finaliser.py",
  "mains hum at %1 Hz removed": "Netzbrummen bei %1 Hz entfernt",
  "background noise reduced, by %1 dB at most": "Hintergrundrauschen um höchstens %1 dB verringert",
  "background noise reduced gently (the stronger cleaning harmed the voice)": "Hintergrundrauschen sanft verringert (die stärkere Reinigung schadete der Stimme)",
  "background left as it is: cleaning it harmed the voice": "Hintergrund belassen: die Reinigung schadete der Stimme",
  "background already clean (%1 dB under the voice)": "Hintergrund bereits sauber (%1 dB unter der Stimme)",
  "background left as it is: music, not noise": "Hintergrund belassen: Musik, kein Rauschen",
  "background left as it is: it changes along the file": "Hintergrund belassen: er ändert sich im Lauf der Datei",
  "uneven voice levels evened out, slowly": "ungleiche Stimmpegel langsam angeglichen",
  "level %1 dB": "Pegel %1 dB", "%1 dB taken from the peaks alone": "%1 dB nur von den Spitzen genommen",
  "voice quality %1 → %2 (DNSMOS, out of 5)": "Stimmqualität %1 → %2 (DNSMOS, von 5)",
 },
 "es": {
  "Sound": "Sonido", "As it is": "Tal cual", "Square (1:1), centred": "Cuadrado (1:1), centrado",
  "Improved: background noise, level": "Mejorado: ruido de fondo, nivel",
  "finaliser.py of the traduction toolkit: mains hum and a steady background noise removed when there are some, the level brought to the norm. The length does not change.":
    "finaliser.py del toolkit traduction: zumbido de red y ruido de fondo constante eliminados si los hay, nivel llevado a la norma. La duración no cambia.",
  "Improve the sound": "Mejorar el sonido", "Continue": "Continuar",
  "The traduction toolkit improves the sound (finaliser.py). It was not found: give its folder, or install it from %1.":
    "El toolkit traduction mejora el sonido (finaliser.py). No se encontró: indique su carpeta, o instálelo desde %1.",
  "finaliser.py is not in this folder.": "finaliser.py no está en esta carpeta.",
  "finaliser.py is not in the toolkit folder %1.": "finaliser.py no está en la carpeta del toolkit %1.",
  "the sound could not be improved (finaliser.py): %1": "no se pudo mejorar el sonido (finaliser.py): %1",
  "Sound: %1": "Sonido: %1", "Channels": "Canales", "Hum and rumble": "Zumbido y retumbo", "Analysis": "Análisis",
  "Background noise": "Ruido de fondo", "Levelling": "Nivelación", "Level": "Nivel", "Fades": "Fundidos", "Check": "Control",
  "Frame": "Encuadre", "square (1:1), the centre of the picture": "cuadrado (1:1), el centro de la imagen", "finished by finaliser.py": "acabado por finaliser.py",
  "mains hum at %1 Hz removed": "zumbido de red a %1 Hz eliminado",
  "background noise reduced, by %1 dB at most": "ruido de fondo reducido, %1 dB como máximo",
  "background noise reduced gently (the stronger cleaning harmed the voice)": "ruido de fondo reducido suavemente (la limpieza más fuerte dañaba la voz)",
  "background left as it is: cleaning it harmed the voice": "fondo dejado tal cual: limpiarlo dañaba la voz",
  "background already clean (%1 dB under the voice)": "fondo ya limpio (%1 dB por debajo de la voz)",
  "background left as it is: music, not noise": "fondo dejado tal cual: música, no ruido",
  "background left as it is: it changes along the file": "fondo dejado tal cual: cambia a lo largo del archivo",
  "uneven voice levels evened out, slowly": "niveles de voz desiguales igualados, lentamente",
  "level %1 dB": "nivel %1 dB", "%1 dB taken from the peaks alone": "%1 dB quitados solo a los picos",
  "voice quality %1 → %2 (DNSMOS, out of 5)": "calidad de la voz %1 → %2 (DNSMOS, sobre 5)",
 },
 "pt": {
  "Sound": "Som", "As it is": "Tal como está", "Square (1:1), centred": "Quadrado (1:1), centrado",
  "Improved: background noise, level": "Melhorado: ruído de fundo, nível",
  "finaliser.py of the traduction toolkit: mains hum and a steady background noise removed when there are some, the level brought to the norm. The length does not change.":
    "finaliser.py do toolkit traduction: zumbido da rede e ruído de fundo constante removidos quando existem, nível levado à norma. A duração não muda.",
  "Improve the sound": "Melhorar o som", "Continue": "Continuar",
  "The traduction toolkit improves the sound (finaliser.py). It was not found: give its folder, or install it from %1.":
    "O toolkit traduction melhora o som (finaliser.py). Não foi encontrado: indique a sua pasta, ou instale-o a partir de %1.",
  "finaliser.py is not in this folder.": "finaliser.py não está nesta pasta.",
  "finaliser.py is not in the toolkit folder %1.": "finaliser.py não está na pasta do toolkit %1.",
  "the sound could not be improved (finaliser.py): %1": "não foi possível melhorar o som (finaliser.py): %1",
  "Sound: %1": "Som: %1", "Channels": "Canais", "Hum and rumble": "Zumbido e ronco", "Analysis": "Análise",
  "Background noise": "Ruído de fundo", "Levelling": "Nivelamento", "Level": "Nível", "Fades": "Fundidos", "Check": "Controlo",
  "Frame": "Enquadramento", "square (1:1), the centre of the picture": "quadrado (1:1), o centro da imagem", "finished by finaliser.py": "acabamento por finaliser.py",
  "mains hum at %1 Hz removed": "zumbido da rede a %1 Hz removido",
  "background noise reduced, by %1 dB at most": "ruído de fundo reduzido, %1 dB no máximo",
  "background noise reduced gently (the stronger cleaning harmed the voice)": "ruído de fundo reduzido suavemente (a limpeza mais forte prejudicava a voz)",
  "background left as it is: cleaning it harmed the voice": "fundo deixado tal como está: limpá-lo prejudicava a voz",
  "background already clean (%1 dB under the voice)": "fundo já limpo (%1 dB abaixo da voz)",
  "background left as it is: music, not noise": "fundo deixado tal como está: música, não ruído",
  "background left as it is: it changes along the file": "fundo deixado tal como está: muda ao longo do ficheiro",
  "uneven voice levels evened out, slowly": "níveis de voz desiguais igualados, lentamente",
  "level %1 dB": "nível %1 dB", "%1 dB taken from the peaks alone": "%1 dB retirados apenas aos picos",
  "voice quality %1 → %2 (DNSMOS, out of 5)": "qualidade da voz %1 → %2 (DNSMOS, em 5)",
 },
 "ru": {
  "Sound": "Звук", "As it is": "Как есть", "Square (1:1), centred": "Квадрат (1:1), по центру",
  "Improved: background noise, level": "Улучшенный: фоновый шум, уровень",
  "finaliser.py of the traduction toolkit: mains hum and a steady background noise removed when there are some, the level brought to the norm. The length does not change.":
    "finaliser.py из набора traduction: сетевой гул и равномерный фоновый шум убираются, если они есть, уровень приводится к норме. Длительность не меняется.",
  "Improve the sound": "Улучшить звук", "Continue": "Продолжить",
  "The traduction toolkit improves the sound (finaliser.py). It was not found: give its folder, or install it from %1.":
    "Набор traduction улучшает звук (finaliser.py). Он не найден: укажите его папку или установите его с %1.",
  "finaliser.py is not in this folder.": "finaliser.py нет в этой папке.",
  "finaliser.py is not in the toolkit folder %1.": "finaliser.py нет в папке набора %1.",
  "the sound could not be improved (finaliser.py): %1": "не удалось улучшить звук (finaliser.py): %1",
  "Sound: %1": "Звук: %1", "Channels": "Каналы", "Hum and rumble": "Гул и рокот", "Analysis": "Анализ",
  "Background noise": "Фоновый шум", "Levelling": "Выравнивание", "Level": "Уровень", "Fades": "Затухания", "Check": "Проверка",
  "Frame": "Кадр", "square (1:1), the centre of the picture": "квадрат (1:1), центр изображения", "finished by finaliser.py": "обработка finaliser.py",
  "mains hum at %1 Hz removed": "сетевой гул на %1 Гц убран",
  "background noise reduced, by %1 dB at most": "фоновый шум уменьшен, не более чем на %1 дБ",
  "background noise reduced gently (the stronger cleaning harmed the voice)": "фоновый шум уменьшен мягко (более сильная чистка портила голос)",
  "background left as it is: cleaning it harmed the voice": "фон оставлен как есть: чистка портила голос",
  "background already clean (%1 dB under the voice)": "фон уже чистый (%1 дБ ниже голоса)",
  "background left as it is: music, not noise": "фон оставлен как есть: музыка, а не шум",
  "background left as it is: it changes along the file": "фон оставлен как есть: он меняется по ходу файла",
  "uneven voice levels evened out, slowly": "неровные уровни голоса выровнены, медленно",
  "level %1 dB": "уровень %1 дБ", "%1 dB taken from the peaks alone": "%1 дБ снято только с пиков",
  "voice quality %1 → %2 (DNSMOS, out of 5)": "качество голоса %1 → %2 (DNSMOS, из 5)",
 },
}
for _code, _more in _TR_SOUND.items():
    _TR.setdefault(_code, {}).update(_more)

# The strings of 1.6.0: Instagram-like captions
_TR_CAPTIONS = {
 "fr": {"Two lines at the bottom": "Deux lignes en bas", "Instagram-like captions": "Légendes façon Instagram",
        "A few big words at a time, centred near the bottom of the picture (higher on a vertical one), the spoken word in yellow: the style of the short videos.":
        "Quelques grands mots à la fois, centrés près du bas de l'image (plus haut sur une vidéo verticale), le mot prononcé en jaune : le style des vidéos courtes."},
 "de": {"Two lines at the bottom": "Zwei Zeilen unten", "Instagram-like captions": "Untertitel im Instagram-Stil",
        "A few big words at a time, centred near the bottom of the picture (higher on a vertical one), the spoken word in yellow: the style of the short videos.":
        "Wenige große Wörter auf einmal, mittig nahe dem unteren Bildrand (bei Hochformat höher), das gesprochene Wort in Gelb: der Stil der Kurzvideos."},
 "es": {"Two lines at the bottom": "Dos líneas abajo", "Instagram-like captions": "Rótulos estilo Instagram",
        "A few big words at a time, centred near the bottom of the picture (higher on a vertical one), the spoken word in yellow: the style of the short videos.":
        "Pocas palabras grandes a la vez, centradas cerca de la parte inferior de la imagen (más arriba en vertical), la palabra pronunciada en amarillo: el estilo de los vídeos cortos."},
 "pt": {"Two lines at the bottom": "Duas linhas em baixo", "Instagram-like captions": "Legendas ao estilo Instagram",
        "A few big words at a time, centred near the bottom of the picture (higher on a vertical one), the spoken word in yellow: the style of the short videos.":
        "Poucas palavras grandes de cada vez, centradas perto da parte inferior da imagem (mais acima na vertical), a palavra dita a amarelo: o estilo dos vídeos curtos."},
 "ru": {"Two lines at the bottom": "Две строки внизу", "Instagram-like captions": "Подписи в стиле Instagram",
        "A few big words at a time, centred near the bottom of the picture (higher on a vertical one), the spoken word in yellow: the style of the short videos.":
        "Несколько крупных слов за раз, по центру у нижнего края кадра (выше на вертикальном видео), произносимое слово жёлтым: стиль коротких видео."},
}
for _code, _more in _TR_CAPTIONS.items():
    _TR.setdefault(_code, {}).update(_more)

# The strings of 1.7.0: the toolkit installs itself
_TR_SETUP = {
 "fr": {
  "Install it here (download, a few MB)": "L'installer ici (téléchargement, quelques Mo)",
  "Downloading the traduction toolkit…": "Téléchargement de la boîte à outils traduction…",
  "Installed in %1. Its libraries will be installed by the app when a feature needs them.": "Installée dans %1. Ses bibliothèques seront installées par l'application quand une fonction en aura besoin.",
  "The download failed: %1": "Le téléchargement a échoué : %1", "The archive does not hold traduire.py.": "L'archive ne contient pas traduire.py.",
  "No Python was found to set the toolkit up with.": "Aucun Python trouvé pour préparer la boîte à outils.",
  "Preparing the toolkit's environment (once)…": "Préparation de l'environnement de la boîte à outils (une fois)…",
  "The toolkit's environment could not be made: %1": "L'environnement de la boîte à outils n'a pas pu être créé : %1",
  "Installing %1 (once)…": "Installation de %1 (une fois)…", "%1 could not be installed: %2": "%1 n'a pas pu être installé : %2",
  "Anthropic API key": "Clé API Anthropic", "Give an Anthropic API key.": "Indiquez une clé API Anthropic.",
  "Fetching %1 (once)…": "Récupération de %1 (une fois)…", "%1 could not be fetched.": "%1 n'a pas pu être récupéré.",
  "ffmpeg and ffprobe were not found on this computer: install ffmpeg.": "ffmpeg et ffprobe sont introuvables sur cet ordinateur : installez ffmpeg.",
  "some of the toolkit's libraries are missing.": "des bibliothèques de la boîte à outils manquent.",
  "this file is silent, or too short to be analysed.": "ce fichier est muet, ou trop court pour être analysé.",
  "this file has no picture.": "ce fichier n'a pas d'image.",
 },
 "de": {
  "Install it here (download, a few MB)": "Hier installieren (Download, wenige MB)",
  "Downloading the traduction toolkit…": "Das traduction-Toolkit wird heruntergeladen…",
  "Installed in %1. Its libraries will be installed by the app when a feature needs them.": "Installiert in %1. Seine Bibliotheken installiert die App, sobald eine Funktion sie braucht.",
  "The download failed: %1": "Der Download ist fehlgeschlagen: %1", "The archive does not hold traduire.py.": "Das Archiv enthält kein traduire.py.",
  "No Python was found to set the toolkit up with.": "Kein Python gefunden, um das Toolkit einzurichten.",
  "Preparing the toolkit's environment (once)…": "Die Umgebung des Toolkits wird vorbereitet (einmalig)…",
  "The toolkit's environment could not be made: %1": "Die Umgebung des Toolkits konnte nicht erstellt werden: %1",
  "Installing %1 (once)…": "%1 wird installiert (einmalig)…", "%1 could not be installed: %2": "%1 konnte nicht installiert werden: %2",
  "Anthropic API key": "Anthropic-API-Schlüssel", "Give an Anthropic API key.": "Geben Sie einen Anthropic-API-Schlüssel an.",
  "Fetching %1 (once)…": "%1 wird geholt (einmalig)…", "%1 could not be fetched.": "%1 konnte nicht geholt werden.",
  "ffmpeg and ffprobe were not found on this computer: install ffmpeg.": "ffmpeg und ffprobe wurden auf diesem Rechner nicht gefunden: Installieren Sie ffmpeg.",
  "some of the toolkit's libraries are missing.": "einige Bibliotheken des Toolkits fehlen.",
  "this file is silent, or too short to be analysed.": "diese Datei ist stumm oder zu kurz für eine Analyse.",
  "this file has no picture.": "diese Datei hat kein Bild.",
 },
 "es": {
  "Install it here (download, a few MB)": "Instalarlo aquí (descarga, unos MB)",
  "Downloading the traduction toolkit…": "Descargando el toolkit traduction…",
  "Installed in %1. Its libraries will be installed by the app when a feature needs them.": "Instalado en %1. La aplicación instalará sus bibliotecas cuando una función las necesite.",
  "The download failed: %1": "La descarga ha fallado: %1", "The archive does not hold traduire.py.": "El archivo no contiene traduire.py.",
  "No Python was found to set the toolkit up with.": "No se encontró ningún Python para preparar el toolkit.",
  "Preparing the toolkit's environment (once)…": "Preparando el entorno del toolkit (una vez)…",
  "The toolkit's environment could not be made: %1": "No se pudo crear el entorno del toolkit: %1",
  "Installing %1 (once)…": "Instalando %1 (una vez)…", "%1 could not be installed: %2": "No se pudo instalar %1: %2",
  "Anthropic API key": "Clave API de Anthropic", "Give an Anthropic API key.": "Indique una clave API de Anthropic.",
  "Fetching %1 (once)…": "Obteniendo %1 (una vez)…", "%1 could not be fetched.": "No se pudo obtener %1.",
  "ffmpeg and ffprobe were not found on this computer: install ffmpeg.": "ffmpeg y ffprobe no se encontraron en este equipo: instale ffmpeg.",
  "some of the toolkit's libraries are missing.": "faltan bibliotecas del toolkit.",
  "this file is silent, or too short to be analysed.": "este archivo es mudo, o demasiado corto para analizarlo.",
  "this file has no picture.": "este archivo no tiene imagen.",
 },
 "pt": {
  "Install it here (download, a few MB)": "Instalá-lo aqui (transferência, alguns MB)",
  "Downloading the traduction toolkit…": "A transferir o toolkit traduction…",
  "Installed in %1. Its libraries will be installed by the app when a feature needs them.": "Instalado em %1. As suas bibliotecas serão instaladas pela aplicação quando uma função precisar delas.",
  "The download failed: %1": "A transferência falhou: %1", "The archive does not hold traduire.py.": "O arquivo não contém traduire.py.",
  "No Python was found to set the toolkit up with.": "Nenhum Python encontrado para preparar o toolkit.",
  "Preparing the toolkit's environment (once)…": "A preparar o ambiente do toolkit (uma vez)…",
  "The toolkit's environment could not be made: %1": "Não foi possível criar o ambiente do toolkit: %1",
  "Installing %1 (once)…": "A instalar %1 (uma vez)…", "%1 could not be installed: %2": "Não foi possível instalar %1: %2",
  "Anthropic API key": "Chave API Anthropic", "Give an Anthropic API key.": "Indique uma chave API Anthropic.",
  "Fetching %1 (once)…": "A obter %1 (uma vez)…", "%1 could not be fetched.": "Não foi possível obter %1.",
  "ffmpeg and ffprobe were not found on this computer: install ffmpeg.": "ffmpeg e ffprobe não foram encontrados neste computador: instale o ffmpeg.",
  "some of the toolkit's libraries are missing.": "faltam bibliotecas do toolkit.",
  "this file is silent, or too short to be analysed.": "este ficheiro é mudo, ou demasiado curto para ser analisado.",
  "this file has no picture.": "este ficheiro não tem imagem.",
 },
 "ru": {
  "Install it here (download, a few MB)": "Установить сюда (загрузка, несколько МБ)",
  "Downloading the traduction toolkit…": "Загрузка набора traduction…",
  "Installed in %1. Its libraries will be installed by the app when a feature needs them.": "Установлен в %1. Его библиотеки приложение установит, когда они понадобятся какой-либо функции.",
  "The download failed: %1": "Загрузка не удалась: %1", "The archive does not hold traduire.py.": "В архиве нет traduire.py.",
  "No Python was found to set the toolkit up with.": "Не найден Python для подготовки набора.",
  "Preparing the toolkit's environment (once)…": "Подготовка окружения набора (один раз)…",
  "The toolkit's environment could not be made: %1": "Не удалось создать окружение набора: %1",
  "Installing %1 (once)…": "Установка %1 (один раз)…", "%1 could not be installed: %2": "Не удалось установить %1: %2",
  "Anthropic API key": "Ключ API Anthropic", "Give an Anthropic API key.": "Укажите ключ API Anthropic.",
  "Fetching %1 (once)…": "Получение %1 (один раз)…", "%1 could not be fetched.": "Не удалось получить %1.",
  "ffmpeg and ffprobe were not found on this computer: install ffmpeg.": "ffmpeg и ffprobe не найдены на этом компьютере: установите ffmpeg.",
  "some of the toolkit's libraries are missing.": "не хватает библиотек набора.",
  "this file is silent, or too short to be analysed.": "этот файл беззвучен или слишком короток для анализа.",
  "this file has no picture.": "в этом файле нет изображения.",
 },
}
for _code, _more in _TR_SETUP.items():
    _TR.setdefault(_code, {}).update(_more)

# The strings of 1.8.0: the getting-started page, Claude Code
_TR_START = {
 "fr": {
  "Getting started": "Prise en main", "Getting started…": "Prise en main…", "Optional —": "Facultatif —", "Model": "Modèle", "« %1 »: %2.": "« %1 » : %2.",
  "the fastest, rough words and timings: good to try the app, not to publish": "le plus rapide, mots et minutages approximatifs : bon pour essayer l'application, pas pour publier",
  "fast, still rough; acceptable for English only": "rapide, encore approximatif ; acceptable pour l'anglais seulement",
  "the default: good words in most languages, about as long as the recording lasts": "le choix par défaut : de bons mots dans la plupart des langues, à peu près la durée de l'enregistrement",
  "better words and names, about three times slower, 1.5 GB": "meilleurs mots et noms propres, environ trois fois plus lent, 1,5 Go",
  "the best words, about ten times slower on a processor, 3 GB on disk and 4 GB of memory": "les meilleurs mots, environ dix fois plus lent sur un processeur, 3 Go sur le disque et 4 Go de mémoire",
  "small and fast; translations to be reread": "petit et rapide ; traductions à relire", "decent translations, a few minutes for a talk": "traductions correctes, quelques minutes pour une causerie",
  "good translations, fast on a Mac with 32 GB": "bonnes traductions, rapide sur un Mac de 32 Go", "the toolkit's best local model; slow without a big graphics card": "le meilleur modèle local du toolkit ; lent sans grosse carte graphique",
  "Quality and cost: Claude gives the best translations; Claude Code costs nothing beyond your plan, the API key pays by the call, both send the text to Anthropic. A local model keeps everything on this computer, slower, and the smaller the model, the rougher the translation.":
    "Qualité et coût : Claude donne les meilleures traductions ; Claude Code ne coûte rien au-delà de votre abonnement, la clé API paie à l'appel, les deux envoient le texte chez Anthropic. Un modèle local garde tout sur cet ordinateur, plus lentement, et plus le modèle est petit, plus la traduction est approximative.",
  "Speed: about the length of the edit on a processor, much less with a graphics card; the length and the picture do not change.": "Vitesse : à peu près la durée du montage sur un processeur, bien moins avec une carte graphique ; la durée et l'image ne changent pas.",
  "Three levels. Level 1 is all you need to cut a video: it works as soon as the app is installed. Levels 2 and 3 are optional extras; if you never translate, skip them, nothing there is needed for the editing. One step at a time, each checked by a real test, each with the button that does the work. You can come back here any time: « Getting started… » on the home page, or Project ▾ › Getting started… while editing.":
    "Trois niveaux. Le niveau 1 suffit pour monter une vidéo : il marche dès que l'application est installée. Les niveaux 2 et 3 sont des suppléments facultatifs ; si vous ne traduisez jamais, sautez-les, rien de ce qui s'y trouve ne sert au montage. Une étape à la fois, chacune vérifiée par un vrai essai, chacune avec le bouton qui fait le travail. Vous pouvez revenir ici à tout moment : « Prise en main… » sur la page d'accueil, ou Projet ▾ › Prise en main… pendant le montage.",
  "Level 1 · Editing": "Niveau 1 · Le montage", "The whole point of the app: open, highlight, produce. Nothing to install.": "Le cœur de l'application : ouvrir, surligner, produire. Rien à installer.",
  "That is enough for me: start editing": "Cela me suffit : commencer à monter",
  "Level 2 · Translation and subtitles — optional": "Niveau 2 · Traduction et sous-titres — facultatif",
  "Only if you want to translate the text, or to cut subtitles with the toolkit's rules. Otherwise skip this level entirely.": "Seulement si vous voulez traduire le texte, ou découper des sous-titres avec les règles de la boîte à outils. Sinon, sautez ce niveau entièrement.",
  "Level 3 · Improved sound — optional": "Niveau 3 · Son amélioré — facultatif",
  "Only if you want the edit's sound cleaned and levelled on the way out. Needs the toolkit of level 2 (not the model).": "Seulement si vous voulez le son du montage nettoyé et mis à niveau à la sortie. Demande la boîte à outils du niveau 2 (pas le modèle).",
  "What this computer has, and the buttons that put the rest in place.": "Ce que cet ordinateur a, et les boutons qui mettent le reste en place.",
  "Three levels. The first works as soon as the app is installed. The next two are optional: one step at a time, each checked by a real test, each with the button that does the work. You can come back here any time: « Getting started… » on the home page, or Project ▾ › Getting started… while editing.":
    "Trois niveaux. Le premier marche dès que l'application est installée. Les deux suivants sont facultatifs : une étape à la fois, chacune vérifiée par un vrai essai, chacune avec le bouton qui fait le travail. Vous pouvez revenir ici à tout moment : « Prise en main… » sur la page d'accueil, ou Projet ▾ › Prise en main… pendant le montage.",
  "Cut a video by its text": "Monter une vidéo par son texte", "Transcribe the speech": "Transcrire la parole",
  "Translate and subtitle: the toolkit": "Traduire et sous-titrer : la boîte à outils", "Translate and subtitle: the language model": "Traduire et sous-titrer : le modèle de langue",
  "Improve the sound": "Améliorer le son", "Check again": "Vérifier à nouveau", "Start editing": "Commencer à monter", "Checking…": "Vérification…", "Working…": "En cours…",
  "Ready: ffmpeg is here. Open a video or a recording, highlight, produce.": "Prêt : ffmpeg est là. Ouvrez une vidéo ou un enregistrement, surlignez, produisez.",
  "ffmpeg is missing. On Linux: sudo apt install ffmpeg, then « Check again ».": "ffmpeg manque. Sur Linux : sudo apt install ffmpeg, puis « Vérifier à nouveau ».",
  "The transcription is missing from this build.": "La transcription manque dans cette version.",
  "faster-whisper is not installed yet: the app installs it in a folder of its own (about 300 MB, once).": "faster-whisper n'est pas encore installé : l'application l'installe dans un dossier à elle (environ 300 Mo, une fois).",
  "Install the transcription": "Installer la transcription",
  "faster-whisper is here. The model « %1 » (%2) is downloaded at the first transcription; or now:": "faster-whisper est là. Le modèle « %1 » (%2) est téléchargé à la première transcription ; ou maintenant :",
  "Download the model now": "Télécharger le modèle maintenant", "Downloading the model « %1 » (%2)…": "Téléchargement du modèle « %1 » (%2)…",
  "Ready: faster-whisper and the model « %1 ». A subtitle file beside the video is used instead when there is one.": "Prêt : faster-whisper et le modèle « %1 ». Un fichier de sous-titres à côté de la vidéo est utilisé à la place quand il y en a un.",
  "Found: %1": "Trouvée : %1",
  "The traduction toolkit does the translation, the subtitles and the sound. It is not on this computer: the app can download it (a few MB, no git).": "La boîte à outils traduction fait la traduction, les sous-titres et le son. Elle n'est pas sur cet ordinateur : l'application peut la télécharger (quelques Mo, sans git).",
  "Install it here": "L'installer ici", "Needs the toolkit (step 2).": "Demande la boîte à outils (étape 2).",
  "Ready: the libraries of finaliser.py are here. « Sound: improved » in the production block uses them.": "Prêt : les bibliothèques de finaliser.py sont là. « Son : amélioré » dans le bloc de production s'en sert.",
  "The libraries (deepfilternet, pyloudnorm, speechmos, with torch: about 500 MB) are installed at the first use, in an environment of the app's own. Or now:": "Les bibliothèques (deepfilternet, pyloudnorm, speechmos, avec torch : environ 500 Mo) s'installent au premier usage, dans un environnement propre à l'application. Ou maintenant :",
  "On this Mac, ffmpeg and ffprobe for Apple silicon are fetched too (2 × 28 MB).": "Sur ce Mac, ffmpeg et ffprobe pour puce Apple sont récupérés aussi (2 × 28 Mo).",
  "Install now": "Installer maintenant",
  "Ollama, on this computer": "Ollama, sur cet ordinateur", "Claude Code, your own plan": "Claude Code, votre abonnement", "Claude, an API key": "Claude, une clé API",
  "Ollama runs the model on this computer. It is not installed: get it from ollama.com (the app on a Mac, one command on Linux), open it, then « Check again ».": "Ollama fait tourner le modèle sur cet ordinateur. Il n'est pas installé : prenez-le sur ollama.com (l'application sur Mac, une commande sur Linux), ouvrez-le, puis « Vérifier à nouveau ».",
  "Get Ollama": "Obtenir Ollama", "Ollama is installed but not running.": "Ollama est installé mais ne tourne pas.", "Start Ollama": "Démarrer Ollama",
  "Ollama answers, but this computer (%1 GB of memory) is too small for a model of the toolkit's family: choose Claude.": "Ollama répond, mais cet ordinateur (%1 Go de mémoire) est trop petit pour un modèle de la famille du toolkit : choisissez Claude.",
  "Ollama answers. This computer (%1 GB of memory) can carry « %2 »%3; the download happens once.": "Ollama répond. Cet ordinateur (%1 Go de mémoire) peut porter « %2 »%3 ; le téléchargement se fait une fois.",
  "Download %1": "Télécharger %1", "Downloading %1… %2 %": "Téléchargement de %1… %2 %", "Downloading %1…": "Téléchargement de %1…",
  "the model is not there after the download": "le modèle n'est pas là après le téléchargement",
  "Ready: Ollama answers and « %1 » replied to a test.": "Prêt : Ollama répond et « %1 » a répondu à un essai.",
  "Ollama answers and « %1 » is here. One test to be sure:": "Ollama répond et « %1 » est là. Un essai pour être sûr :", "Test": "Essayer", "Asking « %1 »…": "Question à « %1 »…",
  "Claude Code is the claude command, on your own Claude plan: no key, no bill by the call. It is not installed; the app can run its installer (from claude.ai).": "Claude Code est la commande claude, sur votre abonnement Claude : pas de clé, pas de facture à l'appel. Il n'est pas installé ; l'application peut lancer son installateur (depuis claude.ai).",
  "Install Claude Code": "Installer Claude Code", "Installing Claude Code…": "Installation de Claude Code…",
  "Ready: Claude Code answers (%1).": "Prêt : Claude Code répond (%1).",
  "Claude Code found: %1. Sign in once with your Claude account (a terminal opens: type /login and follow the browser), then test.": "Claude Code trouvé : %1. Connectez-vous une fois avec votre compte Claude (un terminal s'ouvre : tapez /login et suivez le navigateur), puis essayez.",
  "Asking Claude Code…": "Question à Claude Code…", "Sign in": "Se connecter",
  "No terminal was found: open one yourself, type claude, then /login.": "Aucun terminal trouvé : ouvrez-en un vous-même, tapez claude, puis /login.",
  "Claude Code did not answer in time.": "Claude Code n'a pas répondu à temps.",
  "Claude Code is installed but not signed in: click « Sign in ».": "Claude Code est installé mais pas connecté : cliquez « Se connecter ».",
  "Ready: the key is accepted by Anthropic.": "Prêt : la clé est acceptée par Anthropic.",
  "A key from console.anthropic.com (API Keys › Create Key), paid by the call; the text goes to Anthropic. Paste it, then test.": "Une clé de console.anthropic.com (API Keys › Create Key), payée à l'appel ; le texte part chez Anthropic. Collez-la, puis essayez.",
  "Asking Anthropic…": "Question à Anthropic…", "Test the key": "Essayer la clé", "The key is refused by Anthropic.": "La clé est refusée par Anthropic.",
  "Claude Code (your own plan)": "Claude Code (votre abonnement)", "Claude (API key)": "Claude (clé API)",
  "Claude Code found: %1": "Claude Code trouvé : %1",
  "Claude Code is not installed: « Getting started » on the home page installs it.": "Claude Code n'est pas installé : « Prise en main », sur la page d'accueil, l'installe.",
  "Ollama answers.": "Ollama répond.", "Ollama does not answer: « Getting started » on the home page sets it up.": "Ollama ne répond pas : « Prise en main », sur la page d'accueil, le met en place.",
 },
 "de": {
  "Getting started": "Erste Schritte", "Getting started…": "Erste Schritte…", "Optional —": "Freiwillig —", "Model": "Modell", "« %1 »: %2.": "„%1“: %2.",
  "the fastest, rough words and timings: good to try the app, not to publish": "das schnellste, grobe Wörter und Zeiten: gut zum Ausprobieren, nicht zum Veröffentlichen",
  "fast, still rough; acceptable for English only": "schnell, noch grob; nur für Englisch annehmbar",
  "the default: good words in most languages, about as long as the recording lasts": "die Voreinstellung: gute Wörter in den meisten Sprachen, etwa so lang wie die Aufnahme dauert",
  "better words and names, about three times slower, 1.5 GB": "bessere Wörter und Namen, etwa dreimal langsamer, 1,5 GB",
  "the best words, about ten times slower on a processor, 3 GB on disk and 4 GB of memory": "die besten Wörter, etwa zehnmal langsamer auf einem Prozessor, 3 GB auf der Platte und 4 GB Speicher",
  "small and fast; translations to be reread": "klein und schnell; Übersetzungen zum Nachlesen", "decent translations, a few minutes for a talk": "ordentliche Übersetzungen, einige Minuten für einen Vortrag",
  "good translations, fast on a Mac with 32 GB": "gute Übersetzungen, schnell auf einem Mac mit 32 GB", "the toolkit's best local model; slow without a big graphics card": "das beste lokale Modell des Toolkits; langsam ohne große Grafikkarte",
  "Quality and cost: Claude gives the best translations; Claude Code costs nothing beyond your plan, the API key pays by the call, both send the text to Anthropic. A local model keeps everything on this computer, slower, and the smaller the model, the rougher the translation.":
    "Qualität und Kosten: Claude liefert die besten Übersetzungen; Claude Code kostet nichts über Ihr Abo hinaus, der API-Schlüssel zahlt pro Aufruf, beide senden den Text an Anthropic. Ein lokales Modell behält alles auf diesem Rechner, langsamer, und je kleiner das Modell, desto gröber die Übersetzung.",
  "Speed: about the length of the edit on a processor, much less with a graphics card; the length and the picture do not change.": "Geschwindigkeit: etwa die Länge des Schnitts auf einem Prozessor, viel weniger mit Grafikkarte; Länge und Bild ändern sich nicht.",
  "Three levels. Level 1 is all you need to cut a video: it works as soon as the app is installed. Levels 2 and 3 are optional extras; if you never translate, skip them, nothing there is needed for the editing. One step at a time, each checked by a real test, each with the button that does the work. You can come back here any time: « Getting started… » on the home page, or Project ▾ › Getting started… while editing.":
    "Drei Stufen. Stufe 1 genügt, um ein Video zu schneiden: sie funktioniert, sobald die App installiert ist. Die Stufen 2 und 3 sind freiwillige Zugaben; wer nie übersetzt, überspringt sie, nichts davon braucht der Schnitt. Ein Schritt nach dem anderen, jeder durch einen echten Test geprüft, jeder mit dem Knopf, der die Arbeit macht. Sie kommen jederzeit hierher zurück: „Erste Schritte…“ auf der Startseite oder Projekt ▾ › Erste Schritte… während des Schneidens.",
  "Level 1 · Editing": "Stufe 1 · Der Schnitt", "The whole point of the app: open, highlight, produce. Nothing to install.": "Der Kern der App: öffnen, markieren, erzeugen. Nichts zu installieren.",
  "That is enough for me: start editing": "Das genügt mir: mit dem Schneiden beginnen",
  "Level 2 · Translation and subtitles — optional": "Stufe 2 · Übersetzung und Untertitel — freiwillig",
  "Only if you want to translate the text, or to cut subtitles with the toolkit's rules. Otherwise skip this level entirely.": "Nur wenn Sie den Text übersetzen oder Untertitel nach den Regeln des Toolkits schneiden wollen. Sonst diese Stufe ganz überspringen.",
  "Level 3 · Improved sound — optional": "Stufe 3 · Verbesserter Ton — freiwillig",
  "Only if you want the edit's sound cleaned and levelled on the way out. Needs the toolkit of level 2 (not the model).": "Nur wenn der Ton des Schnitts beim Export gereinigt und ausgepegelt werden soll. Braucht das Toolkit der Stufe 2 (nicht das Modell).",
  "What this computer has, and the buttons that put the rest in place.": "Was dieser Rechner hat, und die Knöpfe, die den Rest einrichten.",
  "Three levels. The first works as soon as the app is installed. The next two are optional: one step at a time, each checked by a real test, each with the button that does the work. You can come back here any time: « Getting started… » on the home page, or Project ▾ › Getting started… while editing.":
    "Drei Stufen. Die erste funktioniert, sobald die App installiert ist. Die beiden nächsten sind freiwillig: ein Schritt nach dem anderen, jeder durch einen echten Test geprüft, jeder mit dem Knopf, der die Arbeit macht. Sie kommen jederzeit hierher zurück: „Erste Schritte…“ auf der Startseite oder Projekt ▾ › Erste Schritte… während des Schneidens.",
  "Cut a video by its text": "Ein Video über seinen Text schneiden", "Transcribe the speech": "Die Sprache transkribieren",
  "Translate and subtitle: the toolkit": "Übersetzen und untertiteln: das Toolkit", "Translate and subtitle: the language model": "Übersetzen und untertiteln: das Sprachmodell",
  "Improve the sound": "Ton verbessern", "Check again": "Erneut prüfen", "Start editing": "Mit dem Schneiden beginnen", "Checking…": "Prüfung…", "Working…": "Läuft…",
  "Ready: ffmpeg is here. Open a video or a recording, highlight, produce.": "Bereit: ffmpeg ist da. Video oder Aufnahme öffnen, markieren, erzeugen.",
  "ffmpeg is missing. On Linux: sudo apt install ffmpeg, then « Check again ».": "ffmpeg fehlt. Unter Linux: sudo apt install ffmpeg, dann „Erneut prüfen“.",
  "The transcription is missing from this build.": "Die Transkription fehlt in dieser Version.",
  "faster-whisper is not installed yet: the app installs it in a folder of its own (about 300 MB, once).": "faster-whisper ist noch nicht installiert: die App installiert es in einem eigenen Ordner (etwa 300 MB, einmalig).",
  "Install the transcription": "Transkription installieren",
  "faster-whisper is here. The model « %1 » (%2) is downloaded at the first transcription; or now:": "faster-whisper ist da. Das Modell „%1“ (%2) wird bei der ersten Transkription geladen; oder jetzt:",
  "Download the model now": "Modell jetzt laden", "Downloading the model « %1 » (%2)…": "Modell „%1“ (%2) wird geladen…",
  "Ready: faster-whisper and the model « %1 ». A subtitle file beside the video is used instead when there is one.": "Bereit: faster-whisper und das Modell „%1“. Eine Untertiteldatei neben dem Video wird stattdessen verwendet, wenn es eine gibt.",
  "Found: %1": "Gefunden: %1",
  "The traduction toolkit does the translation, the subtitles and the sound. It is not on this computer: the app can download it (a few MB, no git).": "Das traduction-Toolkit macht die Übersetzung, die Untertitel und den Ton. Es ist nicht auf diesem Rechner: die App kann es herunterladen (wenige MB, ohne git).",
  "Install it here": "Hier installieren", "Needs the toolkit (step 2).": "Braucht das Toolkit (Schritt 2).",
  "Ready: the libraries of finaliser.py are here. « Sound: improved » in the production block uses them.": "Bereit: die Bibliotheken von finaliser.py sind da. „Ton: verbessert“ im Produktionsblock nutzt sie.",
  "The libraries (deepfilternet, pyloudnorm, speechmos, with torch: about 500 MB) are installed at the first use, in an environment of the app's own. Or now:": "Die Bibliotheken (deepfilternet, pyloudnorm, speechmos, mit torch: etwa 500 MB) werden beim ersten Gebrauch in einer eigenen Umgebung der App installiert. Oder jetzt:",
  "On this Mac, ffmpeg and ffprobe for Apple silicon are fetched too (2 × 28 MB).": "Auf diesem Mac werden auch ffmpeg und ffprobe für Apple Silicon geholt (2 × 28 MB).",
  "Install now": "Jetzt installieren",
  "Ollama, on this computer": "Ollama, auf diesem Rechner", "Claude Code, your own plan": "Claude Code, Ihr eigenes Abo", "Claude, an API key": "Claude, ein API-Schlüssel",
  "Ollama runs the model on this computer. It is not installed: get it from ollama.com (the app on a Mac, one command on Linux), open it, then « Check again ».": "Ollama lässt das Modell auf diesem Rechner laufen. Es ist nicht installiert: holen Sie es von ollama.com (die App auf dem Mac, ein Befehl unter Linux), öffnen Sie es, dann „Erneut prüfen“.",
  "Get Ollama": "Ollama holen", "Ollama is installed but not running.": "Ollama ist installiert, läuft aber nicht.", "Start Ollama": "Ollama starten",
  "Ollama answers, but this computer (%1 GB of memory) is too small for a model of the toolkit's family: choose Claude.": "Ollama antwortet, aber dieser Rechner (%1 GB Speicher) ist zu klein für ein Modell aus der Familie des Toolkits: wählen Sie Claude.",
  "Ollama answers. This computer (%1 GB of memory) can carry « %2 »%3; the download happens once.": "Ollama antwortet. Dieser Rechner (%1 GB Speicher) trägt „%2“%3; der Download geschieht einmalig.",
  "Download %1": "%1 laden", "Downloading %1… %2 %": "%1 wird geladen… %2 %", "Downloading %1…": "%1 wird geladen…",
  "the model is not there after the download": "das Modell ist nach dem Download nicht da",
  "Ready: Ollama answers and « %1 » replied to a test.": "Bereit: Ollama antwortet und „%1“ hat auf einen Test geantwortet.",
  "Ollama answers and « %1 » is here. One test to be sure:": "Ollama antwortet und „%1“ ist da. Ein Test zur Sicherheit:", "Test": "Testen", "Asking « %1 »…": "Frage an „%1“…",
  "Claude Code is the claude command, on your own Claude plan: no key, no bill by the call. It is not installed; the app can run its installer (from claude.ai).": "Claude Code ist der Befehl claude, auf Ihrem eigenen Claude-Abo: kein Schlüssel, keine Abrechnung pro Aufruf. Er ist nicht installiert; die App kann seinen Installer ausführen (von claude.ai).",
  "Install Claude Code": "Claude Code installieren", "Installing Claude Code…": "Claude Code wird installiert…",
  "Ready: Claude Code answers (%1).": "Bereit: Claude Code antwortet (%1).",
  "Claude Code found: %1. Sign in once with your Claude account (a terminal opens: type /login and follow the browser), then test.": "Claude Code gefunden: %1. Melden Sie sich einmal mit Ihrem Claude-Konto an (ein Terminal öffnet sich: /login eingeben und dem Browser folgen), dann testen.",
  "Asking Claude Code…": "Frage an Claude Code…", "Sign in": "Anmelden",
  "No terminal was found: open one yourself, type claude, then /login.": "Kein Terminal gefunden: öffnen Sie selbst eines, tippen Sie claude, dann /login.",
  "Claude Code did not answer in time.": "Claude Code hat nicht rechtzeitig geantwortet.",
  "Claude Code is installed but not signed in: click « Sign in ».": "Claude Code ist installiert, aber nicht angemeldet: klicken Sie „Anmelden“.",
  "Ready: the key is accepted by Anthropic.": "Bereit: der Schlüssel wird von Anthropic angenommen.",
  "A key from console.anthropic.com (API Keys › Create Key), paid by the call; the text goes to Anthropic. Paste it, then test.": "Ein Schlüssel von console.anthropic.com (API Keys › Create Key), pro Aufruf bezahlt; der Text geht an Anthropic. Einfügen, dann testen.",
  "Asking Anthropic…": "Frage an Anthropic…", "Test the key": "Schlüssel testen", "The key is refused by Anthropic.": "Der Schlüssel wird von Anthropic abgelehnt.",
  "Claude Code (your own plan)": "Claude Code (Ihr eigenes Abo)", "Claude (API key)": "Claude (API-Schlüssel)",
  "Claude Code found: %1": "Claude Code gefunden: %1",
  "Claude Code is not installed: « Getting started » on the home page installs it.": "Claude Code ist nicht installiert: „Erste Schritte“ auf der Startseite installiert es.",
  "Ollama answers.": "Ollama antwortet.", "Ollama does not answer: « Getting started » on the home page sets it up.": "Ollama antwortet nicht: „Erste Schritte“ auf der Startseite richtet es ein.",
 },
 "es": {
  "Getting started": "Primeros pasos", "Getting started…": "Primeros pasos…", "Optional —": "Opcional —", "Model": "Modelo", "« %1 »: %2.": "« %1 »: %2.",
  "the fastest, rough words and timings: good to try the app, not to publish": "el más rápido, palabras y tiempos aproximados: bueno para probar la aplicación, no para publicar",
  "fast, still rough; acceptable for English only": "rápido, aún aproximado; aceptable solo para inglés",
  "the default: good words in most languages, about as long as the recording lasts": "el predeterminado: buenas palabras en la mayoría de idiomas, más o menos lo que dura la grabación",
  "better words and names, about three times slower, 1.5 GB": "mejores palabras y nombres, unas tres veces más lento, 1,5 GB",
  "the best words, about ten times slower on a processor, 3 GB on disk and 4 GB of memory": "las mejores palabras, unas diez veces más lento en un procesador, 3 GB en disco y 4 GB de memoria",
  "small and fast; translations to be reread": "pequeño y rápido; traducciones para releer", "decent translations, a few minutes for a talk": "traducciones decentes, unos minutos para una charla",
  "good translations, fast on a Mac with 32 GB": "buenas traducciones, rápido en un Mac de 32 GB", "the toolkit's best local model; slow without a big graphics card": "el mejor modelo local del toolkit; lento sin una gran tarjeta gráfica",
  "Quality and cost: Claude gives the best translations; Claude Code costs nothing beyond your plan, the API key pays by the call, both send the text to Anthropic. A local model keeps everything on this computer, slower, and the smaller the model, the rougher the translation.":
    "Calidad y coste: Claude da las mejores traducciones; Claude Code no cuesta nada más allá de su suscripción, la clave API paga por llamada, ambos envían el texto a Anthropic. Un modelo local lo guarda todo en este equipo, más despacio, y cuanto más pequeño el modelo, más tosca la traducción.",
  "Speed: about the length of the edit on a processor, much less with a graphics card; the length and the picture do not change.": "Velocidad: más o menos la duración del montaje en un procesador, mucho menos con tarjeta gráfica; la duración y la imagen no cambian.",
  "Three levels. Level 1 is all you need to cut a video: it works as soon as the app is installed. Levels 2 and 3 are optional extras; if you never translate, skip them, nothing there is needed for the editing. One step at a time, each checked by a real test, each with the button that does the work. You can come back here any time: « Getting started… » on the home page, or Project ▾ › Getting started… while editing.":
    "Tres niveles. El nivel 1 basta para montar un vídeo: funciona en cuanto la aplicación está instalada. Los niveles 2 y 3 son extras opcionales; si nunca traduce, sáltelos, nada de eso hace falta para el montaje. Un paso a la vez, cada uno comprobado con una prueba real, cada uno con el botón que hace el trabajo. Puede volver aquí cuando quiera: « Primeros pasos… » en la página de inicio, o Proyecto ▾ › Primeros pasos… durante el montaje.",
  "Level 1 · Editing": "Nivel 1 · El montaje", "The whole point of the app: open, highlight, produce. Nothing to install.": "El corazón de la aplicación: abrir, resaltar, producir. Nada que instalar.",
  "That is enough for me: start editing": "Con esto me basta: empezar a montar",
  "Level 2 · Translation and subtitles — optional": "Nivel 2 · Traducción y subtítulos — opcional",
  "Only if you want to translate the text, or to cut subtitles with the toolkit's rules. Otherwise skip this level entirely.": "Solo si quiere traducir el texto, o cortar subtítulos con las reglas del toolkit. Si no, sáltese este nivel por completo.",
  "Level 3 · Improved sound — optional": "Nivel 3 · Sonido mejorado — opcional",
  "Only if you want the edit's sound cleaned and levelled on the way out. Needs the toolkit of level 2 (not the model).": "Solo si quiere el sonido del montaje limpiado y nivelado a la salida. Necesita el toolkit del nivel 2 (no el modelo).",
  "What this computer has, and the buttons that put the rest in place.": "Lo que tiene este equipo, y los botones que ponen el resto en su sitio.",
  "Three levels. The first works as soon as the app is installed. The next two are optional: one step at a time, each checked by a real test, each with the button that does the work. You can come back here any time: « Getting started… » on the home page, or Project ▾ › Getting started… while editing.":
    "Tres niveles. El primero funciona en cuanto la aplicación está instalada. Los dos siguientes son opcionales: un paso a la vez, cada uno comprobado con una prueba real, cada uno con el botón que hace el trabajo. Puede volver aquí cuando quiera: « Primeros pasos… » en la página de inicio, o Proyecto ▾ › Primeros pasos… durante el montaje.",
  "Cut a video by its text": "Montar un vídeo por su texto", "Transcribe the speech": "Transcribir el habla",
  "Translate and subtitle: the toolkit": "Traducir y subtitular: el toolkit", "Translate and subtitle: the language model": "Traducir y subtitular: el modelo de lenguaje",
  "Improve the sound": "Mejorar el sonido", "Check again": "Comprobar de nuevo", "Start editing": "Empezar a montar", "Checking…": "Comprobando…", "Working…": "En curso…",
  "Ready: ffmpeg is here. Open a video or a recording, highlight, produce.": "Listo: ffmpeg está aquí. Abra un vídeo o una grabación, resalte, produzca.",
  "ffmpeg is missing. On Linux: sudo apt install ffmpeg, then « Check again ».": "Falta ffmpeg. En Linux: sudo apt install ffmpeg, luego « Comprobar de nuevo ».",
  "The transcription is missing from this build.": "La transcripción falta en esta versión.",
  "faster-whisper is not installed yet: the app installs it in a folder of its own (about 300 MB, once).": "faster-whisper aún no está instalado: la aplicación lo instala en una carpeta propia (unos 300 MB, una vez).",
  "Install the transcription": "Instalar la transcripción",
  "faster-whisper is here. The model « %1 » (%2) is downloaded at the first transcription; or now:": "faster-whisper está aquí. El modelo « %1 » (%2) se descarga en la primera transcripción; o ahora:",
  "Download the model now": "Descargar el modelo ahora", "Downloading the model « %1 » (%2)…": "Descargando el modelo « %1 » (%2)…",
  "Ready: faster-whisper and the model « %1 ». A subtitle file beside the video is used instead when there is one.": "Listo: faster-whisper y el modelo « %1 ». Si hay un archivo de subtítulos junto al vídeo, se usa en su lugar.",
  "Found: %1": "Encontrado: %1",
  "The traduction toolkit does the translation, the subtitles and the sound. It is not on this computer: the app can download it (a few MB, no git).": "El toolkit traduction hace la traducción, los subtítulos y el sonido. No está en este equipo: la aplicación puede descargarlo (unos MB, sin git).",
  "Install it here": "Instalarlo aquí", "Needs the toolkit (step 2).": "Necesita el toolkit (paso 2).",
  "Ready: the libraries of finaliser.py are here. « Sound: improved » in the production block uses them.": "Listo: las bibliotecas de finaliser.py están aquí. « Sonido: mejorado » en el bloque de producción las usa.",
  "The libraries (deepfilternet, pyloudnorm, speechmos, with torch: about 500 MB) are installed at the first use, in an environment of the app's own. Or now:": "Las bibliotecas (deepfilternet, pyloudnorm, speechmos, con torch: unos 500 MB) se instalan en el primer uso, en un entorno propio de la aplicación. O ahora:",
  "On this Mac, ffmpeg and ffprobe for Apple silicon are fetched too (2 × 28 MB).": "En este Mac también se obtienen ffmpeg y ffprobe para Apple silicon (2 × 28 MB).",
  "Install now": "Instalar ahora",
  "Ollama, on this computer": "Ollama, en este equipo", "Claude Code, your own plan": "Claude Code, su propia suscripción", "Claude, an API key": "Claude, una clave API",
  "Ollama runs the model on this computer. It is not installed: get it from ollama.com (the app on a Mac, one command on Linux), open it, then « Check again ».": "Ollama ejecuta el modelo en este equipo. No está instalado: obténgalo en ollama.com (la aplicación en Mac, un comando en Linux), ábralo y luego « Comprobar de nuevo ».",
  "Get Ollama": "Obtener Ollama", "Ollama is installed but not running.": "Ollama está instalado pero no se está ejecutando.", "Start Ollama": "Iniciar Ollama",
  "Ollama answers, but this computer (%1 GB of memory) is too small for a model of the toolkit's family: choose Claude.": "Ollama responde, pero este equipo (%1 GB de memoria) es demasiado pequeño para un modelo de la familia del toolkit: elija Claude.",
  "Ollama answers. This computer (%1 GB of memory) can carry « %2 »%3; the download happens once.": "Ollama responde. Este equipo (%1 GB de memoria) puede con « %2 »%3; la descarga se hace una vez.",
  "Download %1": "Descargar %1", "Downloading %1… %2 %": "Descargando %1… %2 %", "Downloading %1…": "Descargando %1…",
  "the model is not there after the download": "el modelo no está tras la descarga",
  "Ready: Ollama answers and « %1 » replied to a test.": "Listo: Ollama responde y « %1 » contestó a una prueba.",
  "Ollama answers and « %1 » is here. One test to be sure:": "Ollama responde y « %1 » está aquí. Una prueba para estar seguros:", "Test": "Probar", "Asking « %1 »…": "Preguntando a « %1 »…",
  "Claude Code is the claude command, on your own Claude plan: no key, no bill by the call. It is not installed; the app can run its installer (from claude.ai).": "Claude Code es el comando claude, con su propia suscripción a Claude: sin clave, sin factura por llamada. No está instalado; la aplicación puede ejecutar su instalador (desde claude.ai).",
  "Install Claude Code": "Instalar Claude Code", "Installing Claude Code…": "Instalando Claude Code…",
  "Ready: Claude Code answers (%1).": "Listo: Claude Code responde (%1).",
  "Claude Code found: %1. Sign in once with your Claude account (a terminal opens: type /login and follow the browser), then test.": "Claude Code encontrado: %1. Inicie sesión una vez con su cuenta de Claude (se abre un terminal: escriba /login y siga el navegador), luego pruebe.",
  "Asking Claude Code…": "Preguntando a Claude Code…", "Sign in": "Iniciar sesión",
  "No terminal was found: open one yourself, type claude, then /login.": "No se encontró ningún terminal: abra uno usted mismo, escriba claude y luego /login.",
  "Claude Code did not answer in time.": "Claude Code no respondió a tiempo.",
  "Claude Code is installed but not signed in: click « Sign in ».": "Claude Code está instalado pero sin sesión: pulse « Iniciar sesión ».",
  "Ready: the key is accepted by Anthropic.": "Listo: Anthropic acepta la clave.",
  "A key from console.anthropic.com (API Keys › Create Key), paid by the call; the text goes to Anthropic. Paste it, then test.": "Una clave de console.anthropic.com (API Keys › Create Key), pagada por llamada; el texto va a Anthropic. Péguela y luego pruebe.",
  "Asking Anthropic…": "Preguntando a Anthropic…", "Test the key": "Probar la clave", "The key is refused by Anthropic.": "Anthropic rechaza la clave.",
  "Claude Code (your own plan)": "Claude Code (su propia suscripción)", "Claude (API key)": "Claude (clave API)",
  "Claude Code found: %1": "Claude Code encontrado: %1",
  "Claude Code is not installed: « Getting started » on the home page installs it.": "Claude Code no está instalado: « Primeros pasos », en la página de inicio, lo instala.",
  "Ollama answers.": "Ollama responde.", "Ollama does not answer: « Getting started » on the home page sets it up.": "Ollama no responde: « Primeros pasos », en la página de inicio, lo configura.",
 },
 "pt": {
  "Getting started": "Primeiros passos", "Getting started…": "Primeiros passos…", "Optional —": "Opcional —", "Model": "Modelo", "« %1 »: %2.": "« %1 »: %2.",
  "the fastest, rough words and timings: good to try the app, not to publish": "o mais rápido, palavras e tempos aproximados: bom para experimentar a aplicação, não para publicar",
  "fast, still rough; acceptable for English only": "rápido, ainda aproximado; aceitável só para inglês",
  "the default: good words in most languages, about as long as the recording lasts": "a predefinição: boas palavras na maioria das línguas, mais ou menos a duração da gravação",
  "better words and names, about three times slower, 1.5 GB": "melhores palavras e nomes, cerca de três vezes mais lento, 1,5 GB",
  "the best words, about ten times slower on a processor, 3 GB on disk and 4 GB of memory": "as melhores palavras, cerca de dez vezes mais lento num processador, 3 GB em disco e 4 GB de memória",
  "small and fast; translations to be reread": "pequeno e rápido; traduções a reler", "decent translations, a few minutes for a talk": "traduções razoáveis, alguns minutos para uma palestra",
  "good translations, fast on a Mac with 32 GB": "boas traduções, rápido num Mac de 32 GB", "the toolkit's best local model; slow without a big graphics card": "o melhor modelo local do toolkit; lento sem uma grande placa gráfica",
  "Quality and cost: Claude gives the best translations; Claude Code costs nothing beyond your plan, the API key pays by the call, both send the text to Anthropic. A local model keeps everything on this computer, slower, and the smaller the model, the rougher the translation.":
    "Qualidade e custo: o Claude dá as melhores traduções; o Claude Code não custa nada além da sua subscrição, a chave API paga por chamada, ambos enviam o texto à Anthropic. Um modelo local guarda tudo neste computador, mais devagar, e quanto mais pequeno o modelo, mais grosseira a tradução.",
  "Speed: about the length of the edit on a processor, much less with a graphics card; the length and the picture do not change.": "Velocidade: cerca da duração da montagem num processador, muito menos com placa gráfica; a duração e a imagem não mudam.",
  "Three levels. Level 1 is all you need to cut a video: it works as soon as the app is installed. Levels 2 and 3 are optional extras; if you never translate, skip them, nothing there is needed for the editing. One step at a time, each checked by a real test, each with the button that does the work. You can come back here any time: « Getting started… » on the home page, or Project ▾ › Getting started… while editing.":
    "Três níveis. O nível 1 chega para montar um vídeo: funciona assim que a aplicação está instalada. Os níveis 2 e 3 são extras opcionais; se nunca traduzir, salte-os, nada daí é preciso para a montagem. Um passo de cada vez, cada um verificado por um teste real, cada um com o botão que faz o trabalho. Pode voltar aqui a qualquer momento: « Primeiros passos… » na página inicial, ou Projeto ▾ › Primeiros passos… durante a montagem.",
  "Level 1 · Editing": "Nível 1 · A montagem", "The whole point of the app: open, highlight, produce. Nothing to install.": "O essencial da aplicação: abrir, sublinhar, produzir. Nada a instalar.",
  "That is enough for me: start editing": "Isto chega-me: começar a montar",
  "Level 2 · Translation and subtitles — optional": "Nível 2 · Tradução e legendas — opcional",
  "Only if you want to translate the text, or to cut subtitles with the toolkit's rules. Otherwise skip this level entirely.": "Só se quiser traduzir o texto, ou cortar legendas com as regras do toolkit. Caso contrário, salte este nível por completo.",
  "Level 3 · Improved sound — optional": "Nível 3 · Som melhorado — opcional",
  "Only if you want the edit's sound cleaned and levelled on the way out. Needs the toolkit of level 2 (not the model).": "Só se quiser o som da montagem limpo e nivelado à saída. Precisa do toolkit do nível 2 (não do modelo).",
  "What this computer has, and the buttons that put the rest in place.": "O que este computador tem, e os botões que põem o resto no lugar.",
  "Three levels. The first works as soon as the app is installed. The next two are optional: one step at a time, each checked by a real test, each with the button that does the work. You can come back here any time: « Getting started… » on the home page, or Project ▾ › Getting started… while editing.":
    "Três níveis. O primeiro funciona assim que a aplicação está instalada. Os dois seguintes são opcionais: um passo de cada vez, cada um verificado por um teste real, cada um com o botão que faz o trabalho. Pode voltar aqui a qualquer momento: « Primeiros passos… » na página inicial, ou Projeto ▾ › Primeiros passos… durante a montagem.",
  "Cut a video by its text": "Montar um vídeo pelo seu texto", "Transcribe the speech": "Transcrever a fala",
  "Translate and subtitle: the toolkit": "Traduzir e legendar: o toolkit", "Translate and subtitle: the language model": "Traduzir e legendar: o modelo de linguagem",
  "Improve the sound": "Melhorar o som", "Check again": "Verificar de novo", "Start editing": "Começar a montar", "Checking…": "A verificar…", "Working…": "Em curso…",
  "Ready: ffmpeg is here. Open a video or a recording, highlight, produce.": "Pronto: o ffmpeg está aqui. Abra um vídeo ou uma gravação, sublinhe, produza.",
  "ffmpeg is missing. On Linux: sudo apt install ffmpeg, then « Check again ».": "Falta o ffmpeg. No Linux: sudo apt install ffmpeg, depois « Verificar de novo ».",
  "The transcription is missing from this build.": "A transcrição falta nesta versão.",
  "faster-whisper is not installed yet: the app installs it in a folder of its own (about 300 MB, once).": "O faster-whisper ainda não está instalado: a aplicação instala-o numa pasta própria (cerca de 300 MB, uma vez).",
  "Install the transcription": "Instalar a transcrição",
  "faster-whisper is here. The model « %1 » (%2) is downloaded at the first transcription; or now:": "O faster-whisper está aqui. O modelo « %1 » (%2) é transferido na primeira transcrição; ou agora:",
  "Download the model now": "Transferir o modelo agora", "Downloading the model « %1 » (%2)…": "A transferir o modelo « %1 » (%2)…",
  "Ready: faster-whisper and the model « %1 ». A subtitle file beside the video is used instead when there is one.": "Pronto: faster-whisper e o modelo « %1 ». Um ficheiro de legendas ao lado do vídeo é usado em vez disso quando existe.",
  "Found: %1": "Encontrado: %1",
  "The traduction toolkit does the translation, the subtitles and the sound. It is not on this computer: the app can download it (a few MB, no git).": "O toolkit traduction faz a tradução, as legendas e o som. Não está neste computador: a aplicação pode transferi-lo (alguns MB, sem git).",
  "Install it here": "Instalá-lo aqui", "Needs the toolkit (step 2).": "Precisa do toolkit (passo 2).",
  "Ready: the libraries of finaliser.py are here. « Sound: improved » in the production block uses them.": "Pronto: as bibliotecas do finaliser.py estão aqui. « Som: melhorado » no bloco de produção usa-as.",
  "The libraries (deepfilternet, pyloudnorm, speechmos, with torch: about 500 MB) are installed at the first use, in an environment of the app's own. Or now:": "As bibliotecas (deepfilternet, pyloudnorm, speechmos, com torch: cerca de 500 MB) instalam-se no primeiro uso, num ambiente próprio da aplicação. Ou agora:",
  "On this Mac, ffmpeg and ffprobe for Apple silicon are fetched too (2 × 28 MB).": "Neste Mac, ffmpeg e ffprobe para Apple silicon são obtidos também (2 × 28 MB).",
  "Install now": "Instalar agora",
  "Ollama, on this computer": "Ollama, neste computador", "Claude Code, your own plan": "Claude Code, a sua subscrição", "Claude, an API key": "Claude, uma chave API",
  "Ollama runs the model on this computer. It is not installed: get it from ollama.com (the app on a Mac, one command on Linux), open it, then « Check again ».": "O Ollama corre o modelo neste computador. Não está instalado: obtenha-o em ollama.com (a aplicação no Mac, um comando no Linux), abra-o, depois « Verificar de novo ».",
  "Get Ollama": "Obter o Ollama", "Ollama is installed but not running.": "O Ollama está instalado mas não está a correr.", "Start Ollama": "Iniciar o Ollama",
  "Ollama answers, but this computer (%1 GB of memory) is too small for a model of the toolkit's family: choose Claude.": "O Ollama responde, mas este computador (%1 GB de memória) é demasiado pequeno para um modelo da família do toolkit: escolha o Claude.",
  "Ollama answers. This computer (%1 GB of memory) can carry « %2 »%3; the download happens once.": "O Ollama responde. Este computador (%1 GB de memória) aguenta « %2 »%3; a transferência faz-se uma vez.",
  "Download %1": "Transferir %1", "Downloading %1… %2 %": "A transferir %1… %2 %", "Downloading %1…": "A transferir %1…",
  "the model is not there after the download": "o modelo não está lá depois da transferência",
  "Ready: Ollama answers and « %1 » replied to a test.": "Pronto: o Ollama responde e « %1 » respondeu a um teste.",
  "Ollama answers and « %1 » is here. One test to be sure:": "O Ollama responde e « %1 » está aqui. Um teste para ter a certeza:", "Test": "Testar", "Asking « %1 »…": "A perguntar a « %1 »…",
  "Claude Code is the claude command, on your own Claude plan: no key, no bill by the call. It is not installed; the app can run its installer (from claude.ai).": "O Claude Code é o comando claude, na sua própria subscrição Claude: sem chave, sem fatura por chamada. Não está instalado; a aplicação pode correr o seu instalador (de claude.ai).",
  "Install Claude Code": "Instalar o Claude Code", "Installing Claude Code…": "A instalar o Claude Code…",
  "Ready: Claude Code answers (%1).": "Pronto: o Claude Code responde (%1).",
  "Claude Code found: %1. Sign in once with your Claude account (a terminal opens: type /login and follow the browser), then test.": "Claude Code encontrado: %1. Inicie sessão uma vez com a sua conta Claude (abre-se um terminal: escreva /login e siga o navegador), depois teste.",
  "Asking Claude Code…": "A perguntar ao Claude Code…", "Sign in": "Iniciar sessão",
  "No terminal was found: open one yourself, type claude, then /login.": "Nenhum terminal encontrado: abra um você mesmo, escreva claude, depois /login.",
  "Claude Code did not answer in time.": "O Claude Code não respondeu a tempo.",
  "Claude Code is installed but not signed in: click « Sign in ».": "O Claude Code está instalado mas sem sessão: clique « Iniciar sessão ».",
  "Ready: the key is accepted by Anthropic.": "Pronto: a chave é aceite pela Anthropic.",
  "A key from console.anthropic.com (API Keys › Create Key), paid by the call; the text goes to Anthropic. Paste it, then test.": "Uma chave de console.anthropic.com (API Keys › Create Key), paga por chamada; o texto vai para a Anthropic. Cole-a, depois teste.",
  "Asking Anthropic…": "A perguntar à Anthropic…", "Test the key": "Testar a chave", "The key is refused by Anthropic.": "A chave é recusada pela Anthropic.",
  "Claude Code (your own plan)": "Claude Code (a sua subscrição)", "Claude (API key)": "Claude (chave API)",
  "Claude Code found: %1": "Claude Code encontrado: %1",
  "Claude Code is not installed: « Getting started » on the home page installs it.": "O Claude Code não está instalado: « Primeiros passos », na página inicial, instala-o.",
  "Ollama answers.": "O Ollama responde.", "Ollama does not answer: « Getting started » on the home page sets it up.": "O Ollama não responde: « Primeiros passos », na página inicial, configura-o.",
 },
 "ru": {
  "Getting started": "Первые шаги", "Getting started…": "Первые шаги…", "Optional —": "Необязательно —", "Model": "Модель", "« %1 »: %2.": "«%1»: %2.",
  "the fastest, rough words and timings: good to try the app, not to publish": "самая быстрая, слова и тайминги грубые: годится попробовать приложение, не публиковать",
  "fast, still rough; acceptable for English only": "быстрая, всё ещё грубая; приемлема только для английского",
  "the default: good words in most languages, about as long as the recording lasts": "по умолчанию: хорошие слова на большинстве языков, примерно столько же, сколько длится запись",
  "better words and names, about three times slower, 1.5 GB": "лучше слова и имена, примерно втрое медленнее, 1,5 ГБ",
  "the best words, about ten times slower on a processor, 3 GB on disk and 4 GB of memory": "лучшие слова, примерно в десять раз медленнее на процессоре, 3 ГБ на диске и 4 ГБ памяти",
  "small and fast; translations to be reread": "маленькая и быстрая; переводы нужно перечитывать", "decent translations, a few minutes for a talk": "приличные переводы, несколько минут на беседу",
  "good translations, fast on a Mac with 32 GB": "хорошие переводы, быстро на Mac с 32 ГБ", "the toolkit's best local model; slow without a big graphics card": "лучшая локальная модель набора; медленно без мощной видеокарты",
  "Quality and cost: Claude gives the best translations; Claude Code costs nothing beyond your plan, the API key pays by the call, both send the text to Anthropic. A local model keeps everything on this computer, slower, and the smaller the model, the rougher the translation.":
    "Качество и цена: Claude даёт лучшие переводы; Claude Code не стоит ничего сверх подписки, ключ API платит за вызов, оба отправляют текст в Anthropic. Локальная модель держит всё на этом компьютере, медленнее, и чем меньше модель, тем грубее перевод.",
  "Speed: about the length of the edit on a processor, much less with a graphics card; the length and the picture do not change.": "Скорость: примерно длительность монтажа на процессоре, намного меньше с видеокартой; длительность и изображение не меняются.",
  "Three levels. Level 1 is all you need to cut a video: it works as soon as the app is installed. Levels 2 and 3 are optional extras; if you never translate, skip them, nothing there is needed for the editing. One step at a time, each checked by a real test, each with the button that does the work. You can come back here any time: « Getting started… » on the home page, or Project ▾ › Getting started… while editing.":
    "Три уровня. Уровня 1 достаточно для монтажа видео: он работает сразу после установки. Уровни 2 и 3 — необязательные дополнения; если вы никогда не переводите, пропустите их, для монтажа ничего из этого не нужно. По одному шагу, каждый проверяется реальной пробой, у каждого есть кнопка, которая делает работу. Сюда можно вернуться в любой момент: «Первые шаги…» на главной странице или Проект ▾ › Первые шаги… во время монтажа.",
  "Level 1 · Editing": "Уровень 1 · Монтаж", "The whole point of the app: open, highlight, produce. Nothing to install.": "Суть приложения: открыть, выделить, создать. Ничего устанавливать не нужно.",
  "That is enough for me: start editing": "Мне этого достаточно: начать монтаж",
  "Level 2 · Translation and subtitles — optional": "Уровень 2 · Перевод и субтитры — необязательно",
  "Only if you want to translate the text, or to cut subtitles with the toolkit's rules. Otherwise skip this level entirely.": "Только если вы хотите переводить текст или резать субтитры по правилам набора. Иначе пропустите этот уровень целиком.",
  "Level 3 · Improved sound — optional": "Уровень 3 · Улучшенный звук — необязательно",
  "Only if you want the edit's sound cleaned and levelled on the way out. Needs the toolkit of level 2 (not the model).": "Только если вы хотите, чтобы звук монтажа чистился и выравнивался на выходе. Нужен набор уровня 2 (не модель).",
  "What this computer has, and the buttons that put the rest in place.": "Что есть на этом компьютере, и кнопки, которые добавят остальное.",
  "Three levels. The first works as soon as the app is installed. The next two are optional: one step at a time, each checked by a real test, each with the button that does the work. You can come back here any time: « Getting started… » on the home page, or Project ▾ › Getting started… while editing.":
    "Три уровня. Первый работает сразу после установки. Два следующих необязательны: по одному шагу, каждый проверяется реальной пробой, у каждого есть кнопка, которая делает работу. Сюда можно вернуться в любой момент: «Первые шаги…» на главной странице или Проект ▾ › Первые шаги… во время монтажа.",
  "Cut a video by its text": "Монтаж видео по его тексту", "Transcribe the speech": "Расшифровка речи",
  "Translate and subtitle: the toolkit": "Перевод и субтитры: набор инструментов", "Translate and subtitle: the language model": "Перевод и субтитры: языковая модель",
  "Improve the sound": "Улучшить звук", "Check again": "Проверить снова", "Start editing": "Начать монтаж", "Checking…": "Проверка…", "Working…": "Выполняется…",
  "Ready: ffmpeg is here. Open a video or a recording, highlight, produce.": "Готово: ffmpeg на месте. Откройте видео или запись, выделите, создайте.",
  "ffmpeg is missing. On Linux: sudo apt install ffmpeg, then « Check again ».": "Нет ffmpeg. В Linux: sudo apt install ffmpeg, затем «Проверить снова».",
  "The transcription is missing from this build.": "В этой сборке нет расшифровки.",
  "faster-whisper is not installed yet: the app installs it in a folder of its own (about 300 MB, once).": "faster-whisper ещё не установлен: приложение установит его в собственную папку (около 300 МБ, один раз).",
  "Install the transcription": "Установить расшифровку",
  "faster-whisper is here. The model « %1 » (%2) is downloaded at the first transcription; or now:": "faster-whisper на месте. Модель «%1» (%2) загружается при первой расшифровке; или сейчас:",
  "Download the model now": "Загрузить модель сейчас", "Downloading the model « %1 » (%2)…": "Загрузка модели «%1» (%2)…",
  "Ready: faster-whisper and the model « %1 ». A subtitle file beside the video is used instead when there is one.": "Готово: faster-whisper и модель «%1». Файл субтитров рядом с видео используется вместо неё, если он есть.",
  "Found: %1": "Найден: %1",
  "The traduction toolkit does the translation, the subtitles and the sound. It is not on this computer: the app can download it (a few MB, no git).": "Набор traduction делает перевод, субтитры и звук. Его нет на этом компьютере: приложение может загрузить его (несколько МБ, без git).",
  "Install it here": "Установить сюда", "Needs the toolkit (step 2).": "Нужен набор инструментов (шаг 2).",
  "Ready: the libraries of finaliser.py are here. « Sound: improved » in the production block uses them.": "Готово: библиотеки finaliser.py на месте. «Звук: улучшенный» в блоке создания использует их.",
  "The libraries (deepfilternet, pyloudnorm, speechmos, with torch: about 500 MB) are installed at the first use, in an environment of the app's own. Or now:": "Библиотеки (deepfilternet, pyloudnorm, speechmos, с torch: около 500 МБ) устанавливаются при первом использовании в собственное окружение приложения. Или сейчас:",
  "On this Mac, ffmpeg and ffprobe for Apple silicon are fetched too (2 × 28 MB).": "На этом Mac также загружаются ffmpeg и ffprobe для Apple silicon (2 × 28 МБ).",
  "Install now": "Установить сейчас",
  "Ollama, on this computer": "Ollama, на этом компьютере", "Claude Code, your own plan": "Claude Code, ваша подписка", "Claude, an API key": "Claude, ключ API",
  "Ollama runs the model on this computer. It is not installed: get it from ollama.com (the app on a Mac, one command on Linux), open it, then « Check again ».": "Ollama запускает модель на этом компьютере. Он не установлен: возьмите его на ollama.com (приложение на Mac, одна команда в Linux), откройте, затем «Проверить снова».",
  "Get Ollama": "Получить Ollama", "Ollama is installed but not running.": "Ollama установлен, но не запущен.", "Start Ollama": "Запустить Ollama",
  "Ollama answers, but this computer (%1 GB of memory) is too small for a model of the toolkit's family: choose Claude.": "Ollama отвечает, но этот компьютер (%1 ГБ памяти) слишком мал для модели из семейства набора: выберите Claude.",
  "Ollama answers. This computer (%1 GB of memory) can carry « %2 »%3; the download happens once.": "Ollama отвечает. Этот компьютер (%1 ГБ памяти) потянет «%2»%3; загрузка выполняется один раз.",
  "Download %1": "Загрузить %1", "Downloading %1… %2 %": "Загрузка %1… %2 %", "Downloading %1…": "Загрузка %1…",
  "the model is not there after the download": "после загрузки модели нет",
  "Ready: Ollama answers and « %1 » replied to a test.": "Готово: Ollama отвечает, и «%1» ответила на пробу.",
  "Ollama answers and « %1 » is here. One test to be sure:": "Ollama отвечает, и «%1» на месте. Одна проба для уверенности:", "Test": "Проверить", "Asking « %1 »…": "Вопрос к «%1»…",
  "Claude Code is the claude command, on your own Claude plan: no key, no bill by the call. It is not installed; the app can run its installer (from claude.ai).": "Claude Code — это команда claude на вашей подписке Claude: без ключа и без оплаты за вызов. Он не установлен; приложение может запустить его установщик (с claude.ai).",
  "Install Claude Code": "Установить Claude Code", "Installing Claude Code…": "Установка Claude Code…",
  "Ready: Claude Code answers (%1).": "Готово: Claude Code отвечает (%1).",
  "Claude Code found: %1. Sign in once with your Claude account (a terminal opens: type /login and follow the browser), then test.": "Claude Code найден: %1. Войдите один раз со своей учётной записью Claude (откроется терминал: введите /login и следуйте браузеру), затем проверьте.",
  "Asking Claude Code…": "Вопрос к Claude Code…", "Sign in": "Войти",
  "No terminal was found: open one yourself, type claude, then /login.": "Терминал не найден: откройте его сами, введите claude, затем /login.",
  "Claude Code did not answer in time.": "Claude Code не ответил вовремя.",
  "Claude Code is installed but not signed in: click « Sign in ».": "Claude Code установлен, но вход не выполнен: нажмите «Войти».",
  "Ready: the key is accepted by Anthropic.": "Готово: Anthropic принимает ключ.",
  "A key from console.anthropic.com (API Keys › Create Key), paid by the call; the text goes to Anthropic. Paste it, then test.": "Ключ с console.anthropic.com (API Keys › Create Key), оплата за вызов; текст уходит в Anthropic. Вставьте его, затем проверьте.",
  "Asking Anthropic…": "Вопрос к Anthropic…", "Test the key": "Проверить ключ", "The key is refused by Anthropic.": "Anthropic отклоняет ключ.",
  "Claude Code (your own plan)": "Claude Code (ваша подписка)", "Claude (API key)": "Claude (ключ API)",
  "Claude Code found: %1": "Claude Code найден: %1",
  "Claude Code is not installed: « Getting started » on the home page installs it.": "Claude Code не установлен: «Первые шаги» на главной странице установят его.",
  "Ollama answers.": "Ollama отвечает.", "Ollama does not answer: « Getting started » on the home page sets it up.": "Ollama не отвечает: «Первые шаги» на главной странице настроят его.",
 },
}
for _code, _more in _TR_START.items():
    _TR.setdefault(_code, {}).update(_more)

# The strings of 1.9.0: the graphics card made free before the sound is improved
_TR_GPU = {
 "fr": {"Waiting for the graphics card (another task of the toolkit is using it)…": "En attente de la carte graphique (une autre tâche de la boîte à outils l'utilise)…",
        "Freeing the graphics card…": "Libération de la carte graphique…"},
 "de": {"Waiting for the graphics card (another task of the toolkit is using it)…": "Warten auf die Grafikkarte (eine andere Aufgabe des Werkzeugkastens benutzt sie)…",
        "Freeing the graphics card…": "Die Grafikkarte wird freigegeben…"},
 "es": {"Waiting for the graphics card (another task of the toolkit is using it)…": "Esperando la tarjeta gráfica (otra tarea de la caja de herramientas la está usando)…",
        "Freeing the graphics card…": "Liberando la tarjeta gráfica…"},
 "pt": {"Waiting for the graphics card (another task of the toolkit is using it)…": "À espera da placa gráfica (outra tarefa da caixa de ferramentas está a usá-la)…",
        "Freeing the graphics card…": "A libertar a placa gráfica…"},
 "ru": {"Waiting for the graphics card (another task of the toolkit is using it)…": "Ожидание видеокарты (её использует другая задача набора инструментов)…",
        "Freeing the graphics card…": "Освобождение видеокарты…"},
}
for _code, _more in _TR_GPU.items():
    _TR.setdefault(_code, {}).update(_more)


# The strings of 1.12.2: the model's download tells how far it is
_TR_MODEL = {
 "fr": {"Downloading the model « %1 »: %2 of about %3 (%4 %).": "Téléchargement du modèle « %1 » : %2 sur environ %3 (%4 %)."},
 "de": {"Downloading the model « %1 »: %2 of about %3 (%4 %).": "Modell „%1“ wird geladen: %2 von etwa %3 (%4 %)."},
 "es": {"Downloading the model « %1 »: %2 of about %3 (%4 %).": "Descargando el modelo « %1 »: %2 de unos %3 (%4 %)."},
 "pt": {"Downloading the model « %1 »: %2 of about %3 (%4 %).": "A transferir o modelo « %1 »: %2 de cerca de %3 (%4 %)."},
 "ru": {"Downloading the model « %1 »: %2 of about %3 (%4 %).": "Загрузка модели «%1»: %2 из примерно %3 (%4 %)."},
}
for _code, _more in _TR_MODEL.items():
    _TR.setdefault(_code, {}).update(_more)


# The strings of 1.12.3: the getting started as a wizard, one step per screen
_TR_WIZARD = {
 "fr": {
  'The check failed: %1': 'La vérification a échoué : %1',
  '« %1 » is working: the other steps wait until it is done (one at a time).': "« %1 » est en cours : les autres étapes attendent qu'elle soit finie (une à la fois).",
  'Needs the toolkit: the step « Toolkit », before this one.': "Demande la boîte à outils : l'étape « Boîte à outils », avant celle-ci.",
  'Translation, subtitles, improved sound?': 'Traduction, sous-titres, son amélioré ?',
  "The editing is ready. What follows is optional: only to translate the text, to cut subtitles with the toolkit's rules, or to clean and level the sound. Several hundred MB, a few minutes.": 'Le montage est prêt. La suite est facultative : seulement pour traduire le texte, découper des sous-titres selon les règles de la boîte à outils, ou nettoyer et niveler le son. Quelques centaines de Mo, quelques minutes.',
  'No: start editing': 'Non : commencer à monter',
  'Yes: set them up': 'Oui : les mettre en place',
  'That is all': 'Terminé',
  'You can come back here any time: « Getting started… » on the home page, or Project ▾ › Getting started… while editing.': "Vous pouvez revenir ici à tout moment : « Prise en main… » sur la page d'accueil, ou Projet ▾ › Prise en main… pendant le montage.",
  'Back': 'Retour',
  'Next': 'Suivant',
  'Skip this step': 'Passer cette étape',
  'Editing': 'Montage',
  'Transcription': 'Transcription',
  'Toolkit': 'Boîte à outils',
  'Language model': 'Modèle de langue',
  'Sound': 'Son',
  'Step %1 of %2': 'Étape %1 sur %2',
 },
 "de": {
  'The check failed: %1': 'Die Prüfung ist fehlgeschlagen: %1',
  '« %1 » is working: the other steps wait until it is done (one at a time).': '„%1“ läuft: die anderen Schritte warten, bis er fertig ist (einer nach dem anderen).',
  'Needs the toolkit: the step « Toolkit », before this one.': 'Braucht den Werkzeugkasten: den Schritt „Werkzeugkasten“ davor.',
  'Translation, subtitles, improved sound?': 'Übersetzung, Untertitel, verbesserter Ton?',
  "The editing is ready. What follows is optional: only to translate the text, to cut subtitles with the toolkit's rules, or to clean and level the sound. Several hundred MB, a few minutes.": 'Der Schnitt ist bereit. Was folgt, ist freiwillig: nur um den Text zu übersetzen, Untertitel nach den Regeln des Werkzeugkastens zu schneiden oder den Ton zu säubern und anzugleichen. Einige hundert MB, ein paar Minuten.',
  'No: start editing': 'Nein: mit dem Schneiden beginnen',
  'Yes: set them up': 'Ja: einrichten',
  'That is all': 'Fertig',
  'You can come back here any time: « Getting started… » on the home page, or Project ▾ › Getting started… while editing.': 'Sie können jederzeit hierher zurückkehren: „Erste Schritte…“ auf der Startseite oder Projekt ▾ › Erste Schritte… beim Schneiden.',
  'Back': 'Zurück',
  'Next': 'Weiter',
  'Skip this step': 'Diesen Schritt überspringen',
  'Editing': 'Schnitt',
  'Transcription': 'Transkription',
  'Toolkit': 'Werkzeugkasten',
  'Language model': 'Sprachmodell',
  'Sound': 'Ton',
  'Step %1 of %2': 'Schritt %1 von %2',
 },
 "es": {
  'The check failed: %1': 'La comprobación ha fallado: %1',
  '« %1 » is working: the other steps wait until it is done (one at a time).': '« %1 » está en curso: los otros pasos esperan a que termine (uno a la vez).',
  'Needs the toolkit: the step « Toolkit », before this one.': 'Necesita la caja de herramientas: el paso « Caja de herramientas », antes de este.',
  'Translation, subtitles, improved sound?': '¿Traducción, subtítulos, sonido mejorado?',
  "The editing is ready. What follows is optional: only to translate the text, to cut subtitles with the toolkit's rules, or to clean and level the sound. Several hundred MB, a few minutes.": 'El montaje está listo. Lo que sigue es opcional: solo para traducir el texto, cortar subtítulos con las reglas de la caja de herramientas, o limpiar y nivelar el sonido. Unos cientos de MB, unos minutos.',
  'No: start editing': 'No: empezar a montar',
  'Yes: set them up': 'Sí: configurarlos',
  'That is all': 'Terminado',
  'You can come back here any time: « Getting started… » on the home page, or Project ▾ › Getting started… while editing.': 'Puede volver aquí en cualquier momento: « Primeros pasos… » en la página de inicio, o Proyecto ▾ › Primeros pasos… durante el montaje.',
  'Back': 'Atrás',
  'Next': 'Siguiente',
  'Skip this step': 'Saltar este paso',
  'Editing': 'Montaje',
  'Transcription': 'Transcripción',
  'Toolkit': 'Caja de herramientas',
  'Language model': 'Modelo de lenguaje',
  'Sound': 'Sonido',
  'Step %1 of %2': 'Paso %1 de %2',
 },
 "pt": {
  'The check failed: %1': 'A verificação falhou: %1',
  '« %1 » is working: the other steps wait until it is done (one at a time).': '« %1 » está em curso: os outros passos esperam que termine (um de cada vez).',
  'Needs the toolkit: the step « Toolkit », before this one.': 'Precisa da caixa de ferramentas: o passo « Caixa de ferramentas », antes deste.',
  'Translation, subtitles, improved sound?': 'Tradução, legendas, som melhorado?',
  "The editing is ready. What follows is optional: only to translate the text, to cut subtitles with the toolkit's rules, or to clean and level the sound. Several hundred MB, a few minutes.": 'A montagem está pronta. O que se segue é opcional: só para traduzir o texto, cortar legendas com as regras da caixa de ferramentas, ou limpar e nivelar o som. Algumas centenas de MB, alguns minutos.',
  'No: start editing': 'Não: começar a montar',
  'Yes: set them up': 'Sim: configurá-los',
  'That is all': 'Concluído',
  'You can come back here any time: « Getting started… » on the home page, or Project ▾ › Getting started… while editing.': 'Pode voltar aqui a qualquer momento: « Primeiros passos… » na página inicial, ou Projeto ▾ › Primeiros passos… durante a montagem.',
  'Back': 'Voltar',
  'Next': 'Seguinte',
  'Skip this step': 'Saltar este passo',
  'Editing': 'Montagem',
  'Transcription': 'Transcrição',
  'Toolkit': 'Caixa de ferramentas',
  'Language model': 'Modelo de linguagem',
  'Sound': 'Som',
  'Step %1 of %2': 'Passo %1 de %2',
 },
 "ru": {
  'The check failed: %1': 'Проверка не удалась: %1',
  '« %1 » is working: the other steps wait until it is done (one at a time).': '«%1» выполняется: остальные шаги ждут его завершения (по одному).',
  'Needs the toolkit: the step « Toolkit », before this one.': 'Нужен набор инструментов: шаг «Набор инструментов» перед этим.',
  'Translation, subtitles, improved sound?': 'Перевод, субтитры, улучшенный звук?',
  "The editing is ready. What follows is optional: only to translate the text, to cut subtitles with the toolkit's rules, or to clean and level the sound. Several hundred MB, a few minutes.": 'Монтаж готов. Дальнейшее необязательно: только чтобы переводить текст, нарезать субтитры по правилам набора инструментов или очистить и выровнять звук. Несколько сотен МБ, несколько минут.',
  'No: start editing': 'Нет: начать монтаж',
  'Yes: set them up': 'Да: настроить',
  'That is all': 'Готово',
  'You can come back here any time: « Getting started… » on the home page, or Project ▾ › Getting started… while editing.': 'Сюда можно вернуться в любой момент: «Первые шаги…» на главной странице или Проект ▾ › Первые шаги… во время монтажа.',
  'Back': 'Назад',
  'Next': 'Далее',
  'Skip this step': 'Пропустить этот шаг',
  'Editing': 'Монтаж',
  'Transcription': 'Транскрипция',
  'Toolkit': 'Набор инструментов',
  'Language model': 'Языковая модель',
  'Sound': 'Звук',
  'Step %1 of %2': 'Шаг %1 из %2',
 },
}
for _code, _more in _TR_WIZARD.items():
    _TR.setdefault(_code, {}).update(_more)

_TR_SRT = {
 "fr": {
  "Subtitles of this file (.srt), if you have them": "Sous-titres de ce fichier (.srt), si vous en avez",
  "With a subtitle file, the text comes from it: nothing is transcribed.": "Avec un fichier de sous-titres, le texte vient de lui : rien n'est transcrit.",
  "Open · text from the subtitles": "Ouvrir · texte des sous-titres",
  "This is a subtitle file: give the video or the recording it goes with as well.": "C'est un fichier de sous-titres : indiquez aussi la vidéo ou l'enregistrement qui va avec.",
  "These subtitles are those of the file you opened. Cut them again from the text and lose them?": "Ces sous-titres sont ceux du fichier que vous avez ouvert. Les redécouper d'après le texte et les perdre ?",
 },
 "de": {
  "Subtitles of this file (.srt), if you have them": "Untertitel dieser Datei (.srt), falls vorhanden",
  "With a subtitle file, the text comes from it: nothing is transcribed.": "Mit einer Untertiteldatei kommt der Text aus ihr: Es wird nichts transkribiert.",
  "Open · text from the subtitles": "Öffnen · Text aus den Untertiteln",
  "This is a subtitle file: give the video or the recording it goes with as well.": "Das ist eine Untertiteldatei: Geben Sie auch das Video oder die Aufnahme an, zu der sie gehört.",
  "These subtitles are those of the file you opened. Cut them again from the text and lose them?": "Diese Untertitel stammen aus der Datei, die Sie geöffnet haben. Neu aus dem Text schneiden und sie verlieren?",
 },
 "es": {
  "Subtitles of this file (.srt), if you have them": "Subtítulos de este archivo (.srt), si los tiene",
  "With a subtitle file, the text comes from it: nothing is transcribed.": "Con un archivo de subtítulos, el texto sale de él: no se transcribe nada.",
  "Open · text from the subtitles": "Abrir · texto de los subtítulos",
  "This is a subtitle file: give the video or the recording it goes with as well.": "Es un archivo de subtítulos: indique también el vídeo o la grabación que lo acompaña.",
  "These subtitles are those of the file you opened. Cut them again from the text and lose them?": "Estos subtítulos son los del archivo que abrió. ¿Cortarlos de nuevo a partir del texto y perderlos?",
 },
 "pt": {
  "Subtitles of this file (.srt), if you have them": "Legendas deste ficheiro (.srt), se as tiver",
  "With a subtitle file, the text comes from it: nothing is transcribed.": "Com um ficheiro de legendas, o texto vem dele: nada é transcrito.",
  "Open · text from the subtitles": "Abrir · texto das legendas",
  "This is a subtitle file: give the video or the recording it goes with as well.": "É um ficheiro de legendas: indique também o vídeo ou a gravação a que pertence.",
  "These subtitles are those of the file you opened. Cut them again from the text and lose them?": "Estas legendas são as do ficheiro que abriu. Cortá-las de novo a partir do texto e perdê-las?",
 },
 "ru": {
  "Subtitles of this file (.srt), if you have them": "Субтитры этого файла (.srt), если они есть",
  "With a subtitle file, the text comes from it: nothing is transcribed.": "С файлом субтитров текст берётся из него: ничего не расшифровывается.",
  "Open · text from the subtitles": "Открыть · текст из субтитров",
  "This is a subtitle file: give the video or the recording it goes with as well.": "Это файл субтитров: укажите также видео или запись, к которым он относится.",
  "These subtitles are those of the file you opened. Cut them again from the text and lose them?": "Это субтитры из открытого вами файла. Нарезать их заново по тексту и потерять их?",
 },
}
for _code, _more in _TR_SRT.items():
    _TR.setdefault(_code, {}).update(_more)


# The strings of 1.12.4: the getting started as an assistant (steps on the left, progress, details)
_TR_ONBOARD = {
 "fr": {
  'about %1 left': 'environ %1 restant',
  'Begin': 'Commencer',
  'Checking: %1': 'Vérification : %1',
  'Close the getting started': 'Quitter la prise en main',
  'Download: a few MB, once. Stored in: %1.': 'Téléchargement : quelques Mo, une fois. Emplacement : %1.',
  'Download: about 1 GB (PyTorch and the sound libraries), once, plus ffmpeg and ffprobe for Apple silicon on a Mac (2 × 28 MB). Time: 5 to 15 minutes.': 'Téléchargement : environ 1 Go (PyTorch et les bibliothèques du son), une fois, plus ffmpeg et ffprobe pour Apple silicon sur un Mac (2 × 28 Mo). Durée : 5 à 15 minutes.',
  'Download: depends on the choice. Claude Code: about 200 MB; an API key: nothing; Ollama: its app, then the model (5 to 20 GB).': 'Téléchargement : selon le choix. Claude Code : environ 200 Mo ; une clé API : rien ; Ollama : son application, puis le modèle (5 à 20 Go).',
  'Download: nothing, ffmpeg comes with the app.': "Téléchargement : rien, ffmpeg est fourni avec l'application.",
  'Download: the model « %1 », %2, once. Stored in: %3. Time: a few minutes, depending on the connection.': 'Téléchargement : le modèle « %1 », %2, une fois. Emplacement : %3. Durée : quelques minutes, selon la connexion.',
  'Elapsed: %1': 'Temps écoulé : %1',
  'Here is where each step stands. What you skipped can be set up later: « Getting started… » on the home page, or Project ▾ › Getting started… while editing.': "Voici où en est chaque étape. Ce que vous avez passé peut être mis en place plus tard : « Prise en main… » sur la page d'accueil, ou Projet ▾ › Prise en main… pendant le montage.",
  'Hide the details': 'Masquer les détails',
  'Improved sound': 'Son amélioré',
  'Not possible yet': 'Pas encore possible',
  'Not set up': 'Pas en place',
  'Optional': 'Facultatif',
  'Optional. The traduction toolkit translates the text, cuts the subtitles by its rules and improves the sound. If you only edit, skip it, and the two steps after it.': 'Facultatif. La boîte à outils traduction traduit le texte, découpe les sous-titres selon ses règles et améliore le son. Si vous ne faites que monter, passez-la, ainsi que les deux étapes suivantes.',
  'Optional. The translation is written by a language model. Choose where it runs: Claude Code on your own Claude plan, Claude with an API key paid by the call, or Ollama on this computer (free, private, slower).': "Facultatif. La traduction est rédigée par un modèle de langue. Choisissez où il tourne : Claude Code avec votre abonnement Claude, Claude avec une clé API payée à l'appel, ou Ollama sur cet ordinateur (gratuit, privé, plus lent).",
  'Optional. When the edit is produced, removes the background noise and the hum and levels the voice. Needs the translation tools of step 3.': 'Facultatif. À la production du montage, enlève le bruit de fond et le ronflement, et met la voix à niveau. Demande les outils de traduction de l\'étape 3.',
  'Ready': 'Prêt',
  'Show the details': 'Afficher les détails',
  'Skip the optional steps': 'Passer les étapes facultatives',
  'Something went wrong': 'Un problème est survenu',
  'Starting…': 'Démarrage…',
  'Stopped: %1': 'Arrêté : %1',
  'Summary': 'Récapitulatif',
  'The heart of the app: open a video or a recording, highlight the text to keep, produce the edit. It needs ffmpeg, which comes with the app.': "Le cœur de l'application : ouvrir une vidéo ou un enregistrement, surligner le texte à garder, produire le montage. Il faut ffmpeg, fourni avec l'application.",
  'This assistant prepares the app, one step at a time. Only the first two steps matter for editing a video; the three next ones are optional and only serve the translation, the subtitles and the improved sound. Each step says what it is for and what it downloads, then checks itself with a real test. You can skip any step and come back later: « Getting started… » on the home page.': "Cet assistant prépare l'application, une étape à la fois. Seules les deux premières étapes comptent pour monter une vidéo ; les trois suivantes sont facultatives et ne servent qu'à la traduction, aux sous-titres et au son amélioré. Chaque étape dit à quoi elle sert et ce qu'elle télécharge, puis se vérifie par un vrai essai. Vous pouvez passer n'importe quelle étape et revenir plus tard : « Prise en main… » sur la page d'accueil.",
  'To do': 'À faire',
  'Translation toolkit': 'Boîte à outils traduction',
  'Turns the speech into text, word by word with its timing: this text is what you edit. The model runs on this computer, nothing is sent anywhere. A larger model writes better but is slower and heavier.': "Transforme la parole en texte, mot à mot avec son minutage : c'est ce texte que vous montez. Le modèle tourne sur cet ordinateur, rien n'est envoyé nulle part. Un modèle plus grand écrit mieux, mais il est plus lent et plus lourd.",
  'Welcome': 'Bienvenue',
  'What happened is in the details below. You can try again, or skip this step.': "Ce qui s'est passé est dans les détails ci-dessous. Vous pouvez réessayer, ou passer cette étape.",
  'Working: the progress is below.': 'En cours : la progression est ci-dessous.',
  'not ready': 'pas prêt',
  'not set up (optional)': 'pas en place (facultatif)',
  '« %1 » is working. The other steps wait until it is done: one at a time, so that two downloads do not slow each other down.': "« %1 » est en cours. Les autres étapes attendent qu'elle soit finie : une à la fois, pour que deux téléchargements ne se ralentissent pas l'un l'autre.",
 },
 "de": {
  'about %1 left': 'noch etwa %1',
  'Begin': 'Beginnen',
  'Checking: %1': 'Prüfung: %1',
  'Close the getting started': 'Erste Schritte schließen',
  'Download: a few MB, once. Stored in: %1.': 'Download: einige MB, einmalig. Ablage: %1.',
  'Download: about 1 GB (PyTorch and the sound libraries), once, plus ffmpeg and ffprobe for Apple silicon on a Mac (2 × 28 MB). Time: 5 to 15 minutes.': 'Download: etwa 1 GB (PyTorch und die Tonbibliotheken), einmalig, dazu ffmpeg und ffprobe für Apple Silicon auf einem Mac (2 × 28 MB). Dauer: 5 bis 15 Minuten.',
  'Download: depends on the choice. Claude Code: about 200 MB; an API key: nothing; Ollama: its app, then the model (5 to 20 GB).': 'Download: je nach Wahl. Claude Code: etwa 200 MB; ein API-Schlüssel: nichts; Ollama: seine App, dann das Modell (5 bis 20 GB).',
  'Download: nothing, ffmpeg comes with the app.': 'Download: nichts, ffmpeg kommt mit der App.',
  'Download: the model « %1 », %2, once. Stored in: %3. Time: a few minutes, depending on the connection.': 'Download: das Modell „%1“, %2, einmalig. Ablage: %3. Dauer: einige Minuten, je nach Verbindung.',
  'Elapsed: %1': 'Verstrichen: %1',
  'Here is where each step stands. What you skipped can be set up later: « Getting started… » on the home page, or Project ▾ › Getting started… while editing.': 'So steht es um jeden Schritt. Was Sie übersprungen haben, lässt sich später einrichten: „Erste Schritte…“ auf der Startseite oder Projekt ▾ › Erste Schritte… beim Schneiden.',
  'Hide the details': 'Details ausblenden',
  'Improved sound': 'Verbesserter Ton',
  'Not possible yet': 'Noch nicht möglich',
  'Not set up': 'Nicht eingerichtet',
  'Optional': 'Freiwillig',
  'Optional. The traduction toolkit translates the text, cuts the subtitles by its rules and improves the sound. If you only edit, skip it, and the two steps after it.': 'Freiwillig. Der Übersetzungs-Werkzeugkasten übersetzt den Text, schneidet die Untertitel nach seinen Regeln und verbessert den Ton. Wenn Sie nur schneiden, überspringen Sie ihn und die beiden folgenden Schritte.',
  'Optional. The translation is written by a language model. Choose where it runs: Claude Code on your own Claude plan, Claude with an API key paid by the call, or Ollama on this computer (free, private, slower).': 'Freiwillig. Die Übersetzung schreibt ein Sprachmodell. Wählen Sie, wo es läuft: Claude Code mit Ihrem Claude-Abo, Claude mit einem API-Schlüssel, pro Aufruf bezahlt, oder Ollama auf diesem Computer (kostenlos, privat, langsamer).',
  'Optional. When the edit is produced, removes the background noise and the hum and levels the voice. Needs the translation tools of step 3.': 'Freiwillig. Beim Erzeugen des Schnitts entfernt es Hintergrundrauschen und Brummen und gleicht die Stimme an. Braucht die Übersetzungswerkzeuge aus Schritt 3.',
  'Ready': 'Bereit',
  'Show the details': 'Details anzeigen',
  'Skip the optional steps': 'Freiwillige Schritte überspringen',
  'Something went wrong': 'Etwas ist schiefgegangen',
  'Starting…': 'Start…',
  'Stopped: %1': 'Angehalten: %1',
  'Summary': 'Übersicht',
  'The heart of the app: open a video or a recording, highlight the text to keep, produce the edit. It needs ffmpeg, which comes with the app.': 'Der Kern der App: ein Video oder eine Aufnahme öffnen, den zu behaltenden Text markieren, den Schnitt erzeugen. Dafür braucht es ffmpeg, das mit der App kommt.',
  'This assistant prepares the app, one step at a time. Only the first two steps matter for editing a video; the three next ones are optional and only serve the translation, the subtitles and the improved sound. Each step says what it is for and what it downloads, then checks itself with a real test. You can skip any step and come back later: « Getting started… » on the home page.': 'Dieser Assistent richtet die App ein, Schritt für Schritt. Nur die ersten beiden Schritte zählen für den Videoschnitt; die drei folgenden sind freiwillig und dienen nur der Übersetzung, den Untertiteln und dem verbesserten Ton. Jeder Schritt sagt, wozu er dient und was er lädt, und prüft sich dann mit einem echten Test. Sie können jeden Schritt überspringen und später zurückkommen: „Erste Schritte…“ auf der Startseite.',
  'To do': 'Zu tun',
  'Translation toolkit': 'Übersetzungs-Werkzeugkasten',
  'Turns the speech into text, word by word with its timing: this text is what you edit. The model runs on this computer, nothing is sent anywhere. A larger model writes better but is slower and heavier.': 'Macht aus der Sprache Text, Wort für Wort mit seinem Timing: Diesen Text schneiden Sie. Das Modell läuft auf diesem Computer, nichts wird irgendwohin geschickt. Ein größeres Modell schreibt besser, ist aber langsamer und schwerer.',
  'Welcome': 'Willkommen',
  'What happened is in the details below. You can try again, or skip this step.': 'Was passiert ist, steht in den Details unten. Sie können es erneut versuchen oder diesen Schritt überspringen.',
  'Working: the progress is below.': 'Läuft: der Fortschritt steht unten.',
  'not ready': 'nicht bereit',
  'not set up (optional)': 'nicht eingerichtet (freiwillig)',
  '« %1 » is working. The other steps wait until it is done: one at a time, so that two downloads do not slow each other down.': '„%1“ läuft. Die anderen Schritte warten, bis er fertig ist: einer nach dem anderen, damit sich zwei Downloads nicht gegenseitig bremsen.',
 },
 "es": {
  'about %1 left': 'quedan unos %1',
  'Begin': 'Empezar',
  'Checking: %1': 'Comprobando: %1',
  'Close the getting started': 'Cerrar los primeros pasos',
  'Download: a few MB, once. Stored in: %1.': 'Descarga: unos MB, una vez. Ubicación: %1.',
  'Download: about 1 GB (PyTorch and the sound libraries), once, plus ffmpeg and ffprobe for Apple silicon on a Mac (2 × 28 MB). Time: 5 to 15 minutes.': 'Descarga: alrededor de 1 GB (PyTorch y las bibliotecas de sonido), una vez, más ffmpeg y ffprobe para Apple silicon en un Mac (2 × 28 MB). Duración: de 5 a 15 minutos.',
  'Download: depends on the choice. Claude Code: about 200 MB; an API key: nothing; Ollama: its app, then the model (5 to 20 GB).': 'Descarga: según la elección. Claude Code: unos 200 MB; una clave API: nada; Ollama: su aplicación, luego el modelo (de 5 a 20 GB).',
  'Download: nothing, ffmpeg comes with the app.': 'Descarga: nada, ffmpeg viene con la aplicación.',
  'Download: the model « %1 », %2, once. Stored in: %3. Time: a few minutes, depending on the connection.': 'Descarga: el modelo « %1 », %2, una vez. Ubicación: %3. Duración: unos minutos, según la conexión.',
  'Elapsed: %1': 'Tiempo transcurrido: %1',
  'Here is where each step stands. What you skipped can be set up later: « Getting started… » on the home page, or Project ▾ › Getting started… while editing.': 'Así está cada paso. Lo que ha saltado puede configurarse más tarde: « Primeros pasos… » en la página de inicio, o Proyecto ▾ › Primeros pasos… durante el montaje.',
  'Hide the details': 'Ocultar los detalles',
  'Improved sound': 'Sonido mejorado',
  'Not possible yet': 'Aún no es posible',
  'Not set up': 'No configurado',
  'Optional': 'Opcional',
  'Optional. The traduction toolkit translates the text, cuts the subtitles by its rules and improves the sound. If you only edit, skip it, and the two steps after it.': 'Opcional. La caja de herramientas de traducción traduce el texto, corta los subtítulos según sus reglas y mejora el sonido. Si solo monta, sáltela, y también los dos pasos siguientes.',
  'Optional. The translation is written by a language model. Choose where it runs: Claude Code on your own Claude plan, Claude with an API key paid by the call, or Ollama on this computer (free, private, slower).': 'Opcional. La traducción la redacta un modelo de lenguaje. Elija dónde se ejecuta: Claude Code con su suscripción a Claude, Claude con una clave API pagada por llamada, u Ollama en este ordenador (gratis, privado, más lento).',
  'Optional. When the edit is produced, removes the background noise and the hum and levels the voice. Needs the translation tools of step 3.': 'Opcional. Al producir el montaje, quita el ruido de fondo y el zumbido y nivela la voz. Necesita las herramientas de traducción del paso 3.',
  'Ready': 'Listo',
  'Show the details': 'Mostrar los detalles',
  'Skip the optional steps': 'Saltar los pasos opcionales',
  'Something went wrong': 'Algo ha fallado',
  'Starting…': 'Iniciando…',
  'Stopped: %1': 'Detenido: %1',
  'Summary': 'Resumen',
  'The heart of the app: open a video or a recording, highlight the text to keep, produce the edit. It needs ffmpeg, which comes with the app.': 'El corazón de la aplicación: abrir un vídeo o una grabación, resaltar el texto que se conserva, producir el montaje. Necesita ffmpeg, que viene con la aplicación.',
  'This assistant prepares the app, one step at a time. Only the first two steps matter for editing a video; the three next ones are optional and only serve the translation, the subtitles and the improved sound. Each step says what it is for and what it downloads, then checks itself with a real test. You can skip any step and come back later: « Getting started… » on the home page.': 'Este asistente prepara la aplicación, paso a paso. Solo los dos primeros pasos cuentan para montar un vídeo; los tres siguientes son opcionales y solo sirven para la traducción, los subtítulos y el sonido mejorado. Cada paso dice para qué sirve y qué descarga, y luego se comprueba con una prueba real. Puede saltar cualquier paso y volver más tarde: « Primeros pasos… » en la página de inicio.',
  'To do': 'Por hacer',
  'Translation toolkit': 'Caja de herramientas de traducción',
  'Turns the speech into text, word by word with its timing: this text is what you edit. The model runs on this computer, nothing is sent anywhere. A larger model writes better but is slower and heavier.': 'Convierte el habla en texto, palabra por palabra con su tiempo: ese texto es el que usted monta. El modelo se ejecuta en este ordenador, no se envía nada a ninguna parte. Un modelo más grande escribe mejor, pero es más lento y más pesado.',
  'Welcome': 'Bienvenido',
  'What happened is in the details below. You can try again, or skip this step.': 'Lo que ha pasado está en los detalles de abajo. Puede intentarlo de nuevo o saltar este paso.',
  'Working: the progress is below.': 'En curso: el progreso está abajo.',
  'not ready': 'no listo',
  'not set up (optional)': 'no configurado (opcional)',
  '« %1 » is working. The other steps wait until it is done: one at a time, so that two downloads do not slow each other down.': '« %1 » está en curso. Los otros pasos esperan a que termine: uno a la vez, para que dos descargas no se frenen entre sí.',
 },
 "pt": {
  'about %1 left': 'faltam cerca de %1',
  'Begin': 'Começar',
  'Checking: %1': 'A verificar: %1',
  'Close the getting started': 'Fechar os primeiros passos',
  'Download: a few MB, once. Stored in: %1.': 'Transferência: alguns MB, uma vez. Local: %1.',
  'Download: about 1 GB (PyTorch and the sound libraries), once, plus ffmpeg and ffprobe for Apple silicon on a Mac (2 × 28 MB). Time: 5 to 15 minutes.': 'Transferência: cerca de 1 GB (PyTorch e as bibliotecas de som), uma vez, mais ffmpeg e ffprobe para Apple silicon num Mac (2 × 28 MB). Duração: 5 a 15 minutos.',
  'Download: depends on the choice. Claude Code: about 200 MB; an API key: nothing; Ollama: its app, then the model (5 to 20 GB).': 'Transferência: depende da escolha. Claude Code: cerca de 200 MB; uma chave API: nada; Ollama: a sua aplicação, depois o modelo (5 a 20 GB).',
  'Download: nothing, ffmpeg comes with the app.': 'Transferência: nada, o ffmpeg vem com a aplicação.',
  'Download: the model « %1 », %2, once. Stored in: %3. Time: a few minutes, depending on the connection.': 'Transferência: o modelo « %1 », %2, uma vez. Local: %3. Duração: alguns minutos, conforme a ligação.',
  'Elapsed: %1': 'Tempo decorrido: %1',
  'Here is where each step stands. What you skipped can be set up later: « Getting started… » on the home page, or Project ▾ › Getting started… while editing.': 'Eis como está cada passo. O que saltou pode ser configurado mais tarde: « Primeiros passos… » na página inicial, ou Projeto ▾ › Primeiros passos… durante a montagem.',
  'Hide the details': 'Ocultar os detalhes',
  'Improved sound': 'Som melhorado',
  'Not possible yet': 'Ainda não é possível',
  'Not set up': 'Não configurado',
  'Optional': 'Opcional',
  'Optional. The traduction toolkit translates the text, cuts the subtitles by its rules and improves the sound. If you only edit, skip it, and the two steps after it.': 'Opcional. A caixa de ferramentas de tradução traduz o texto, corta as legendas segundo as suas regras e melhora o som. Se só monta, salte-a, e também os dois passos seguintes.',
  'Optional. The translation is written by a language model. Choose where it runs: Claude Code on your own Claude plan, Claude with an API key paid by the call, or Ollama on this computer (free, private, slower).': 'Opcional. A tradução é escrita por um modelo de linguagem. Escolha onde corre: Claude Code com a sua assinatura Claude, Claude com uma chave API paga por chamada, ou Ollama neste computador (grátis, privado, mais lento).',
  'Optional. When the edit is produced, removes the background noise and the hum and levels the voice. Needs the translation tools of step 3.': 'Opcional. Ao produzir a montagem, retira o ruído de fundo e o zumbido e nivela a voz. Precisa das ferramentas de tradução do passo 3.',
  'Ready': 'Pronto',
  'Show the details': 'Mostrar os detalhes',
  'Skip the optional steps': 'Saltar os passos opcionais',
  'Something went wrong': 'Algo correu mal',
  'Starting…': 'A iniciar…',
  'Stopped: %1': 'Parado: %1',
  'Summary': 'Resumo',
  'The heart of the app: open a video or a recording, highlight the text to keep, produce the edit. It needs ffmpeg, which comes with the app.': 'O essencial da aplicação: abrir um vídeo ou uma gravação, sublinhar o texto a manter, produzir a montagem. Precisa do ffmpeg, que vem com a aplicação.',
  'This assistant prepares the app, one step at a time. Only the first two steps matter for editing a video; the three next ones are optional and only serve the translation, the subtitles and the improved sound. Each step says what it is for and what it downloads, then checks itself with a real test. You can skip any step and come back later: « Getting started… » on the home page.': 'Este assistente prepara a aplicação, um passo de cada vez. Só os dois primeiros passos contam para montar um vídeo; os três seguintes são opcionais e só servem para a tradução, as legendas e o som melhorado. Cada passo diz para que serve e o que transfere, e depois verifica-se com um teste real. Pode saltar qualquer passo e voltar mais tarde: « Primeiros passos… » na página inicial.',
  'To do': 'Por fazer',
  'Translation toolkit': 'Caixa de ferramentas de tradução',
  'Turns the speech into text, word by word with its timing: this text is what you edit. The model runs on this computer, nothing is sent anywhere. A larger model writes better but is slower and heavier.': 'Transforma a fala em texto, palavra a palavra com o seu tempo: é este texto que monta. O modelo corre neste computador, nada é enviado para lado nenhum. Um modelo maior escreve melhor, mas é mais lento e mais pesado.',
  'Welcome': 'Bem-vindo',
  'What happened is in the details below. You can try again, or skip this step.': 'O que aconteceu está nos detalhes abaixo. Pode tentar de novo ou saltar este passo.',
  'Working: the progress is below.': 'Em curso: o progresso está abaixo.',
  'not ready': 'não pronto',
  'not set up (optional)': 'não configurado (opcional)',
  '« %1 » is working. The other steps wait until it is done: one at a time, so that two downloads do not slow each other down.': '« %1 » está em curso. Os outros passos esperam que termine: um de cada vez, para que duas transferências não se atrasem uma à outra.',
 },
 "ru": {
  'about %1 left': 'осталось около %1',
  'Begin': 'Начать',
  'Checking: %1': 'Проверка: %1',
  'Close the getting started': 'Закрыть первые шаги',
  'Download: a few MB, once. Stored in: %1.': 'Загрузка: несколько МБ, один раз. Место: %1.',
  'Download: about 1 GB (PyTorch and the sound libraries), once, plus ffmpeg and ffprobe for Apple silicon on a Mac (2 × 28 MB). Time: 5 to 15 minutes.': 'Загрузка: около 1 ГБ (PyTorch и звуковые библиотеки), один раз, плюс ffmpeg и ffprobe для Apple silicon на Mac (2 × 28 МБ). Время: от 5 до 15 минут.',
  'Download: depends on the choice. Claude Code: about 200 MB; an API key: nothing; Ollama: its app, then the model (5 to 20 GB).': 'Загрузка: зависит от выбора. Claude Code: около 200 МБ; ключ API: ничего; Ollama: его приложение, затем модель (от 5 до 20 ГБ).',
  'Download: nothing, ffmpeg comes with the app.': 'Загрузка: ничего, ffmpeg входит в приложение.',
  'Download: the model « %1 », %2, once. Stored in: %3. Time: a few minutes, depending on the connection.': 'Загрузка: модель «%1», %2, один раз. Место: %3. Время: несколько минут, в зависимости от соединения.',
  'Elapsed: %1': 'Прошло: %1',
  'Here is where each step stands. What you skipped can be set up later: « Getting started… » on the home page, or Project ▾ › Getting started… while editing.': 'Вот состояние каждого шага. Пропущенное можно настроить позже: «Первые шаги…» на главной странице или Проект ▾ › Первые шаги… во время монтажа.',
  'Hide the details': 'Скрыть подробности',
  'Improved sound': 'Улучшенный звук',
  'Not possible yet': 'Пока невозможно',
  'Not set up': 'Не настроено',
  'Optional': 'Необязательно',
  'Optional. The traduction toolkit translates the text, cuts the subtitles by its rules and improves the sound. If you only edit, skip it, and the two steps after it.': 'Необязательно. Набор инструментов перевода переводит текст, нарезает субтитры по своим правилам и улучшает звук. Если вы только монтируете, пропустите его и два следующих шага.',
  'Optional. The translation is written by a language model. Choose where it runs: Claude Code on your own Claude plan, Claude with an API key paid by the call, or Ollama on this computer (free, private, slower).': 'Необязательно. Перевод пишет языковая модель. Выберите, где она работает: Claude Code по вашей подписке Claude, Claude с ключом API с оплатой за вызов или Ollama на этом компьютере (бесплатно, приватно, медленнее).',
  'Optional. When the edit is produced, removes the background noise and the hum and levels the voice. Needs the translation tools of step 3.': 'Необязательно. При создании монтажа убирает фоновый шум и гул и выравнивает голос. Нужны инструменты перевода из шага 3.',
  'Ready': 'Готово',
  'Show the details': 'Показать подробности',
  'Skip the optional steps': 'Пропустить необязательные шаги',
  'Something went wrong': 'Что-то пошло не так',
  'Starting…': 'Запуск…',
  'Stopped: %1': 'Остановлено: %1',
  'Summary': 'Итог',
  'The heart of the app: open a video or a recording, highlight the text to keep, produce the edit. It needs ffmpeg, which comes with the app.': 'Суть приложения: открыть видео или запись, выделить текст, который нужно оставить, создать монтаж. Нужен ffmpeg, он входит в приложение.',
  'This assistant prepares the app, one step at a time. Only the first two steps matter for editing a video; the three next ones are optional and only serve the translation, the subtitles and the improved sound. Each step says what it is for and what it downloads, then checks itself with a real test. You can skip any step and come back later: « Getting started… » on the home page.': 'Этот помощник готовит приложение шаг за шагом. Для монтажа видео важны только первые два шага; три следующих необязательны и нужны только для перевода, субтитров и улучшенного звука. Каждый шаг говорит, для чего он и что загружает, а затем проверяет себя настоящим тестом. Любой шаг можно пропустить и вернуться позже: «Первые шаги…» на главной странице.',
  'To do': 'Сделать',
  'Translation toolkit': 'Набор инструментов перевода',
  'Turns the speech into text, word by word with its timing: this text is what you edit. The model runs on this computer, nothing is sent anywhere. A larger model writes better but is slower and heavier.': 'Превращает речь в текст, слово за словом с таймингом: именно этот текст вы монтируете. Модель работает на этом компьютере, ничего никуда не отправляется. Большая модель пишет лучше, но медленнее и тяжелее.',
  'Welcome': 'Добро пожаловать',
  'What happened is in the details below. You can try again, or skip this step.': 'Что произошло — в подробностях ниже. Можно попробовать снова или пропустить этот шаг.',
  'Working: the progress is below.': 'Выполняется: ход работы ниже.',
  'not ready': 'не готово',
  'not set up (optional)': 'не настроено (необязательно)',
  '« %1 » is working. The other steps wait until it is done: one at a time, so that two downloads do not slow each other down.': '«%1» выполняется. Остальные шаги ждут его завершения: по одному, чтобы две загрузки не замедляли друг друга.',
 },
}
for _code, _more in _TR_ONBOARD.items():
    _TR.setdefault(_code, {}).update(_more)


# The strings of 1.16.0: a getting started for everyone, Claude recommended for the translation
_EASY_KEYS = [
 "Welcome! This assistant prepares the app in a few steps. Each one says what it is for and what it downloads, shows the progress, and checks that it works.",
 "To edit your videos, only the first two steps matter. The three next ones are optional: they translate, subtitle and improve the sound. For the translation we recommend Claude, with your Claude plan.",
 "You can skip a step and come back to it later: « Getting started… » on the home page.",
 "Translation tools",
 "Who translates",
 "Optional. The tools that translate the text, cut it into subtitles and improve the sound. If you only want to edit your videos, skip this step and the two after it.",
 "Optional. The translation is written by an artificial intelligence. Recommended: Claude, with your Claude plan (Pro or Max): the best translations, nothing more to pay. Without a plan: an API key paid by use, or Ollama, free and private but slow, for powerful computers only.",
 "Not on this computer yet. The app downloads them for you: a few MB, about a minute.",
 "Install",
 "The model « %1 » (%2) is downloaded at the first transcription, or now with the button below.",
 "Ready: the model « %1 » is here. When a video comes with its subtitle file, that file is used instead.",
 "recommended",
 "Claude plan · recommended",
 "Claude API key",
 "Ollama, local",
 "Claude writes the best translations: with your plan nothing more to pay, with an API key each translation is paid. Ollama keeps everything on this computer, but it is slower and its translations rougher.",
 "Download: Claude Code, about 200 MB, once. Needs a Claude plan (Pro or Max). The text to translate is sent to Anthropic.",
 "Download: nothing. Needs an API key from Anthropic, paid by use. The text to translate is sent to Anthropic.",
 "Download: the Ollama app, then a model of 5 to 20 GB. Everything stays on this computer; needs a powerful one (16 GB of memory or more).",
 "Recommended if you have a Claude plan (Pro or Max): the best translations, nothing more to pay. One button: the app installs Claude Code (about 200 MB), then your browser opens on claude.ai so that you sign in to your account.",
 "Install and sign in",
 "Claude Code is installed. One thing left: sign in to your Claude account. Your browser opens on claude.ai; accept there, then come back here.",
 "Sign in to Claude",
 "Sign in with the Terminal",
 "Ready: signed in to your Claude account. The translations are written by Claude, on your plan.",
 "Installing Claude Code (about 200 MB, once)…",
 "Your browser opened on claude.ai: sign in to your Claude account and click « Authorize ». The app waits here, then goes on by itself.",
 "If the browser did not open, copy this address into it: %1",
 "The sign-in did not finish. Try again, or use « Sign in with the Terminal ».",
 "The browser did not answer within 15 minutes. Try again.",
 "Download: about 1 GB of sound tools, once. Time: 5 to 15 minutes.",
 "Needs the translation tools first (step 3). This button installs both.",
 "Install the tools and the sound",
 "Ready: the sound tools are here. « Sound: improved », when you produce an edit, uses them.",
 "The sound tools (about 1 GB) are installed the first time they are used, or now:",
]
_EASY = {
 "fr": [
  "Bienvenue ! Cet assistant prépare l'application en quelques étapes. Chacune dit à quoi elle sert et ce qu'elle télécharge, montre sa progression et vérifie que tout fonctionne.",
  "Pour monter vos vidéos, seules les deux premières étapes comptent. Les trois suivantes sont facultatives : elles traduisent, sous-titrent et améliorent le son. Pour la traduction, nous recommandons Claude, avec votre abonnement Claude.",
  "Vous pouvez passer une étape et y revenir plus tard : « Prise en main… » sur la page d'accueil.",
  "Outils de traduction",
  "Qui traduit",
  "Facultatif. Les outils qui traduisent le texte, le découpent en sous-titres et améliorent le son. Si vous voulez seulement monter vos vidéos, passez cette étape et les deux suivantes.",
  "Facultatif. La traduction est rédigée par une intelligence artificielle. Recommandé : Claude, avec votre abonnement Claude (Pro ou Max) : les meilleures traductions, rien de plus à payer. Sans abonnement : une clé API payée à l'usage, ou Ollama, gratuit et privé mais lent, réservé aux ordinateurs puissants.",
  "Pas encore sur cet ordinateur. L'application les télécharge pour vous : quelques Mo, environ une minute.",
  "Installer",
  "Le modèle « %1 » (%2) se télécharge à la première transcription, ou dès maintenant avec le bouton ci-dessous.",
  "Prêt : le modèle « %1 » est là. Quand une vidéo est accompagnée de son fichier de sous-titres, c'est ce fichier qui sert.",
  "recommandé",
  "Abonnement Claude · recommandé",
  "Clé API Claude",
  "Ollama, en local",
  "Claude rédige les meilleures traductions : avec votre abonnement, rien de plus à payer ; avec une clé API, chaque traduction est payante. Ollama garde tout sur cet ordinateur, mais il est plus lent et ses traductions plus approximatives.",
  "Téléchargement : Claude Code, environ 200 Mo, une fois. Demande un abonnement Claude (Pro ou Max). Le texte à traduire est envoyé à Anthropic.",
  "Téléchargement : rien. Demande une clé API d'Anthropic, payée à l'usage. Le texte à traduire est envoyé à Anthropic.",
  "Téléchargement : l'application Ollama, puis un modèle de 5 à 20 Go. Tout reste sur cet ordinateur ; il doit être puissant (16 Go de mémoire ou plus).",
  "Recommandé si vous avez un abonnement Claude (Pro ou Max) : les meilleures traductions, rien de plus à payer. Un seul bouton : l'application installe Claude Code (environ 200 Mo), puis votre navigateur s'ouvre sur claude.ai pour que vous vous connectiez à votre compte.",
  "Installer et se connecter",
  "Claude Code est installé. Il reste une chose : vous connecter à votre compte Claude. Votre navigateur s'ouvre sur claude.ai ; acceptez, puis revenez ici.",
  "Se connecter à Claude",
  "Se connecter avec le Terminal",
  "Prêt : connecté à votre compte Claude. Les traductions sont rédigées par Claude, sur votre abonnement.",
  "Installation de Claude Code (environ 200 Mo, une fois)…",
  "Votre navigateur s'est ouvert sur claude.ai : connectez-vous à votre compte Claude et cliquez sur « Autoriser ». L'application attend ici, puis continue toute seule.",
  "Si le navigateur ne s'est pas ouvert, copiez-y cette adresse : %1",
  "La connexion n'a pas abouti. Réessayez, ou utilisez « Se connecter avec le Terminal ».",
  "Le navigateur n'a pas répondu en 15 minutes. Réessayez.",
  "Téléchargement : environ 1 Go d'outils pour le son, une fois. Durée : 5 à 15 minutes.",
  "Demande d'abord les outils de traduction (étape 3). Ce bouton installe les deux.",
  "Installer les outils et le son",
  "Prêt : les outils du son sont là. « Son : amélioré », quand vous produisez un montage, s'en sert.",
  "Les outils du son (environ 1 Go) s'installent à leur première utilisation, ou dès maintenant :",
 ],
 "de": [
  "Willkommen! Dieser Assistent richtet die App in wenigen Schritten ein. Jeder Schritt sagt, wozu er dient und was er herunterlädt, zeigt den Fortschritt und prüft, ob alles funktioniert.",
  "Zum Schneiden Ihrer Videos zählen nur die ersten zwei Schritte. Die drei weiteren sind freiwillig: Sie übersetzen, untertiteln und verbessern den Ton. Für die Übersetzung empfehlen wir Claude mit Ihrem Claude-Abo.",
  "Sie können einen Schritt überspringen und später zurückkommen: „Erste Schritte…“ auf der Startseite.",
  "Übersetzungswerkzeuge",
  "Wer übersetzt",
  "Freiwillig. Die Werkzeuge, die den Text übersetzen, in Untertitel aufteilen und den Ton verbessern. Wenn Sie Ihre Videos nur schneiden möchten, überspringen Sie diesen Schritt und die zwei nächsten.",
  "Freiwillig. Die Übersetzung schreibt eine künstliche Intelligenz. Empfohlen: Claude, mit Ihrem Claude-Abo (Pro oder Max): die besten Übersetzungen, nichts weiter zu bezahlen. Ohne Abo: ein API-Schlüssel, nach Verbrauch bezahlt, oder Ollama, kostenlos und privat, aber langsam, nur für leistungsstarke Computer.",
  "Noch nicht auf diesem Computer. Die App lädt sie für Sie herunter: einige MB, etwa eine Minute.",
  "Installieren",
  "Das Modell „%1“ (%2) wird bei der ersten Transkription heruntergeladen, oder jetzt mit dem Knopf unten.",
  "Bereit: Das Modell „%1“ ist da. Liegt einem Video seine Untertiteldatei bei, wird diese verwendet.",
  "empfohlen",
  "Claude-Abo · empfohlen",
  "Claude-API-Schlüssel",
  "Ollama, lokal",
  "Claude schreibt die besten Übersetzungen: mit Ihrem Abo ohne weitere Kosten, mit einem API-Schlüssel wird jede Übersetzung bezahlt. Ollama behält alles auf diesem Computer, ist aber langsamer und übersetzt gröber.",
  "Download: Claude Code, etwa 200 MB, einmalig. Erfordert ein Claude-Abo (Pro oder Max). Der zu übersetzende Text geht an Anthropic.",
  "Download: nichts. Erfordert einen API-Schlüssel von Anthropic, nach Verbrauch bezahlt. Der zu übersetzende Text geht an Anthropic.",
  "Download: die Ollama-App, dann ein Modell von 5 bis 20 GB. Alles bleibt auf diesem Computer; er muss leistungsstark sein (16 GB Arbeitsspeicher oder mehr).",
  "Empfohlen, wenn Sie ein Claude-Abo haben (Pro oder Max): die besten Übersetzungen, nichts weiter zu bezahlen. Ein Knopf: Die App installiert Claude Code (etwa 200 MB), dann öffnet sich Ihr Browser auf claude.ai, damit Sie sich bei Ihrem Konto anmelden.",
  "Installieren und anmelden",
  "Claude Code ist installiert. Eines fehlt noch: die Anmeldung bei Ihrem Claude-Konto. Ihr Browser öffnet sich auf claude.ai; bestätigen Sie dort und kommen Sie dann hierher zurück.",
  "Bei Claude anmelden",
  "Über das Terminal anmelden",
  "Bereit: bei Ihrem Claude-Konto angemeldet. Die Übersetzungen schreibt Claude, mit Ihrem Abo.",
  "Claude Code wird installiert (etwa 200 MB, einmalig)…",
  "Ihr Browser hat sich auf claude.ai geöffnet: Melden Sie sich bei Ihrem Claude-Konto an und klicken Sie auf „Autorisieren“. Die App wartet hier und macht dann von selbst weiter.",
  "Falls sich der Browser nicht geöffnet hat, kopieren Sie diese Adresse hinein: %1",
  "Die Anmeldung wurde nicht abgeschlossen. Versuchen Sie es erneut oder nutzen Sie „Über das Terminal anmelden“.",
  "Der Browser hat innerhalb von 15 Minuten nicht geantwortet. Versuchen Sie es erneut.",
  "Download: etwa 1 GB Tonwerkzeuge, einmalig. Dauer: 5 bis 15 Minuten.",
  "Erfordert zuerst die Übersetzungswerkzeuge (Schritt 3). Dieser Knopf installiert beides.",
  "Werkzeuge und Ton installieren",
  "Bereit: Die Tonwerkzeuge sind da. „Ton: verbessert“ nutzt sie, wenn Sie einen Schnitt erstellen.",
  "Die Tonwerkzeuge (etwa 1 GB) werden bei der ersten Verwendung installiert, oder jetzt:",
 ],
 "es": [
  "¡Bienvenido! Este asistente prepara la aplicación en unos pocos pasos. Cada uno dice para qué sirve y qué descarga, muestra su progreso y comprueba que todo funciona.",
  "Para editar sus vídeos solo cuentan los dos primeros pasos. Los tres siguientes son opcionales: traducen, subtitulan y mejoran el sonido. Para la traducción recomendamos Claude, con su suscripción a Claude.",
  "Puede saltarse un paso y volver más tarde: « Primeros pasos… » en la página de inicio.",
  "Herramientas de traducción",
  "Quién traduce",
  "Opcional. Las herramientas que traducen el texto, lo dividen en subtítulos y mejoran el sonido. Si solo quiere editar sus vídeos, sáltese este paso y los dos siguientes.",
  "Opcional. La traducción la redacta una inteligencia artificial. Recomendado: Claude, con su suscripción a Claude (Pro o Max): las mejores traducciones, nada más que pagar. Sin suscripción: una clave API pagada por uso, u Ollama, gratuito y privado pero lento, solo para ordenadores potentes.",
  "Todavía no está en este ordenador. La aplicación las descarga por usted: unos MB, alrededor de un minuto.",
  "Instalar",
  "El modelo « %1 » (%2) se descarga en la primera transcripción, o ahora con el botón de abajo.",
  "Listo: el modelo « %1 » está aquí. Cuando un vídeo viene con su archivo de subtítulos, se usa ese archivo.",
  "recomendado",
  "Suscripción Claude · recomendado",
  "Clave API de Claude",
  "Ollama, local",
  "Claude redacta las mejores traducciones: con su suscripción, nada más que pagar; con una clave API, cada traducción se paga. Ollama lo guarda todo en este ordenador, pero es más lento y sus traducciones más toscas.",
  "Descarga: Claude Code, unos 200 MB, una vez. Requiere una suscripción a Claude (Pro o Max). El texto a traducir se envía a Anthropic.",
  "Descarga: nada. Requiere una clave API de Anthropic, pagada por uso. El texto a traducir se envía a Anthropic.",
  "Descarga: la aplicación Ollama y luego un modelo de 5 a 20 GB. Todo se queda en este ordenador; debe ser potente (16 GB de memoria o más).",
  "Recomendado si tiene una suscripción a Claude (Pro o Max): las mejores traducciones, nada más que pagar. Un solo botón: la aplicación instala Claude Code (unos 200 MB) y luego su navegador se abre en claude.ai para que inicie sesión en su cuenta.",
  "Instalar e iniciar sesión",
  "Claude Code está instalado. Falta una cosa: iniciar sesión en su cuenta de Claude. Su navegador se abre en claude.ai; acepte allí y vuelva aquí.",
  "Iniciar sesión en Claude",
  "Iniciar sesión con el Terminal",
  "Listo: sesión iniciada en su cuenta de Claude. Las traducciones las redacta Claude, con su suscripción.",
  "Instalando Claude Code (unos 200 MB, una vez)…",
  "Su navegador se ha abierto en claude.ai: inicie sesión en su cuenta de Claude y haga clic en « Autorizar ». La aplicación espera aquí y luego continúa sola.",
  "Si el navegador no se abrió, copie en él esta dirección: %1",
  "El inicio de sesión no terminó. Vuelva a intentarlo, o use « Iniciar sesión con el Terminal ».",
  "El navegador no respondió en 15 minutos. Vuelva a intentarlo.",
  "Descarga: alrededor de 1 GB de herramientas de sonido, una vez. Duración: de 5 a 15 minutos.",
  "Requiere primero las herramientas de traducción (paso 3). Este botón instala ambas.",
  "Instalar las herramientas y el sonido",
  "Listo: las herramientas de sonido están aquí. « Sonido: mejorado », al producir una edición, las usa.",
  "Las herramientas de sonido (alrededor de 1 GB) se instalan la primera vez que se usan, o ahora:",
 ],
 "pt": [
  "Bem-vindo! Este assistente prepara a aplicação em poucos passos. Cada um diz para que serve e o que descarrega, mostra o progresso e verifica que tudo funciona.",
  "Para editar os seus vídeos, só contam os dois primeiros passos. Os três seguintes são opcionais: traduzem, legendam e melhoram o som. Para a tradução, recomendamos o Claude, com a sua subscrição Claude.",
  "Pode saltar um passo e voltar a ele mais tarde: « Primeiros passos… » na página inicial.",
  "Ferramentas de tradução",
  "Quem traduz",
  "Opcional. As ferramentas que traduzem o texto, o dividem em legendas e melhoram o som. Se só quer editar os seus vídeos, salte este passo e os dois seguintes.",
  "Opcional. A tradução é redigida por uma inteligência artificial. Recomendado: o Claude, com a sua subscrição Claude (Pro ou Max): as melhores traduções, nada mais a pagar. Sem subscrição: uma chave API paga por utilização, ou o Ollama, gratuito e privado mas lento, só para computadores potentes.",
  "Ainda não está neste computador. A aplicação descarrega-as por si: alguns MB, cerca de um minuto.",
  "Instalar",
  "O modelo « %1 » (%2) é descarregado na primeira transcrição, ou agora com o botão abaixo.",
  "Pronto: o modelo « %1 » está aqui. Quando um vídeo vem com o seu ficheiro de legendas, é esse ficheiro que é usado.",
  "recomendado",
  "Subscrição Claude · recomendado",
  "Chave API Claude",
  "Ollama, local",
  "O Claude redige as melhores traduções: com a sua subscrição, nada mais a pagar; com uma chave API, cada tradução é paga. O Ollama mantém tudo neste computador, mas é mais lento e as traduções mais toscas.",
  "Descarga: Claude Code, cerca de 200 MB, uma vez. Requer uma subscrição Claude (Pro ou Max). O texto a traduzir é enviado à Anthropic.",
  "Descarga: nada. Requer uma chave API da Anthropic, paga por utilização. O texto a traduzir é enviado à Anthropic.",
  "Descarga: a aplicação Ollama e depois um modelo de 5 a 20 GB. Tudo fica neste computador; tem de ser potente (16 GB de memória ou mais).",
  "Recomendado se tem uma subscrição Claude (Pro ou Max): as melhores traduções, nada mais a pagar. Um só botão: a aplicação instala o Claude Code (cerca de 200 MB) e depois o seu navegador abre-se em claude.ai para iniciar sessão na sua conta.",
  "Instalar e iniciar sessão",
  "O Claude Code está instalado. Falta uma coisa: iniciar sessão na sua conta Claude. O seu navegador abre-se em claude.ai; aceite lá e depois volte aqui.",
  "Iniciar sessão no Claude",
  "Iniciar sessão com o Terminal",
  "Pronto: sessão iniciada na sua conta Claude. As traduções são redigidas pelo Claude, na sua subscrição.",
  "A instalar o Claude Code (cerca de 200 MB, uma vez)…",
  "O seu navegador abriu-se em claude.ai: inicie sessão na sua conta Claude e clique em « Autorizar ». A aplicação espera aqui e depois continua sozinha.",
  "Se o navegador não se abriu, copie para ele este endereço: %1",
  "O início de sessão não terminou. Tente de novo, ou use « Iniciar sessão com o Terminal ».",
  "O navegador não respondeu em 15 minutos. Tente de novo.",
  "Descarga: cerca de 1 GB de ferramentas de som, uma vez. Duração: 5 a 15 minutos.",
  "Requer primeiro as ferramentas de tradução (passo 3). Este botão instala ambas.",
  "Instalar as ferramentas e o som",
  "Pronto: as ferramentas de som estão aqui. « Som: melhorado », ao produzir uma edição, usa-as.",
  "As ferramentas de som (cerca de 1 GB) são instaladas na primeira utilização, ou agora:",
 ],
 "ru": [
  "Добро пожаловать! Этот помощник настроит приложение за несколько шагов. Каждый шаг объясняет, зачем он нужен и что загружает, показывает ход работы и проверяет, что всё работает.",
  "Для монтажа видео важны только первые два шага. Три следующих необязательны: они переводят, делают субтитры и улучшают звук. Для перевода мы рекомендуем Claude с вашей подпиской Claude.",
  "Шаг можно пропустить и вернуться к нему позже: «Первые шаги…» на главной странице.",
  "Инструменты перевода",
  "Кто переводит",
  "Необязательно. Инструменты, которые переводят текст, делят его на субтитры и улучшают звук. Если вы хотите только монтировать видео, пропустите этот шаг и два следующих.",
  "Необязательно. Перевод пишет искусственный интеллект. Рекомендуется: Claude с вашей подпиской Claude (Pro или Max): лучшие переводы, без доплат. Без подписки: ключ API с оплатой по использованию или Ollama — бесплатно и приватно, но медленно, только для мощных компьютеров.",
  "Пока нет на этом компьютере. Приложение загрузит их само: несколько МБ, около минуты.",
  "Установить",
  "Модель «%1» (%2) загружается при первой расшифровке или сейчас — кнопкой ниже.",
  "Готово: модель «%1» на месте. Если у видео есть свой файл субтитров, используется он.",
  "рекомендуется",
  "Подписка Claude · рекомендуется",
  "Ключ API Claude",
  "Ollama, локально",
  "Claude пишет лучшие переводы: с подпиской — без доплат, с ключом API каждый перевод оплачивается. Ollama хранит всё на этом компьютере, но работает медленнее и переводит грубее.",
  "Загрузка: Claude Code, около 200 МБ, один раз. Нужна подписка Claude (Pro или Max). Текст для перевода отправляется в Anthropic.",
  "Загрузка: ничего. Нужен ключ API от Anthropic с оплатой по использованию. Текст для перевода отправляется в Anthropic.",
  "Загрузка: приложение Ollama, затем модель от 5 до 20 ГБ. Всё остаётся на этом компьютере; он должен быть мощным (16 ГБ памяти или больше).",
  "Рекомендуется, если у вас есть подписка Claude (Pro или Max): лучшие переводы, без доплат. Одна кнопка: приложение установит Claude Code (около 200 МБ), затем ваш браузер откроет claude.ai, чтобы вы вошли в свою учётную запись.",
  "Установить и войти",
  "Claude Code установлен. Осталось одно: войти в учётную запись Claude. Браузер откроет claude.ai; подтвердите там и вернитесь сюда.",
  "Войти в Claude",
  "Войти через Терминал",
  "Готово: вход в учётную запись Claude выполнен. Переводы пишет Claude по вашей подписке.",
  "Установка Claude Code (около 200 МБ, один раз)…",
  "Браузер открыл claude.ai: войдите в учётную запись Claude и нажмите «Authorize». Приложение ждёт здесь и продолжит само.",
  "Если браузер не открылся, скопируйте в него этот адрес: %1",
  "Вход не завершён. Попробуйте ещё раз или используйте «Войти через Терминал».",
  "Браузер не ответил за 15 минут. Попробуйте ещё раз.",
  "Загрузка: около 1 ГБ инструментов для звука, один раз. Время: от 5 до 15 минут.",
  "Сначала нужны инструменты перевода (шаг 3). Эта кнопка установит и то и другое.",
  "Установить инструменты и звук",
  "Готово: инструменты для звука на месте. «Звук: улучшенный» использует их при создании монтажа.",
  "Инструменты для звука (около 1 ГБ) устанавливаются при первом использовании или сейчас:",
 ],
}
for _code, _vals in _EASY.items():
    assert len(_vals) == len(_EASY_KEYS), _code
    _TR.setdefault(_code, {}).update(zip(_EASY_KEYS, _vals))


# The strings of 1.10.0: the memory looked at before a heavy step
_TR_MEMORY = {
 "fr": {"Not enough free memory": 'Pas assez de mémoire libre',
        "About %1 GB of memory are free on this computer, and this step needs about %2 GB. Close the apps that use the most memory (a browser with many tabs, another editor, a local model…), then « Check again ». Going on anyway may slow the computer down, or freeze it.": "Environ %1 Go de mémoire sont libres sur cet ordinateur, et cette étape en demande environ %2 Go. Fermez les applications qui en utilisent le plus (un navigateur avec beaucoup d'onglets, un autre logiciel de montage, un modèle local…), puis « Vérifier à nouveau ». Continuer quand même peut ralentir l'ordinateur, voire le figer.",
        "The computer says its memory is under pressure. Close the apps that use the most memory (a browser with many tabs, another editor, a local model…), then « Check again ». Going on anyway may slow the computer down, or freeze it.": "L'ordinateur signale que sa mémoire est sous pression. Fermez les applications qui en utilisent le plus (un navigateur avec beaucoup d'onglets, un autre logiciel de montage, un modèle local…), puis « Vérifier à nouveau ». Continuer quand même peut ralentir l'ordinateur, voire le figer.",
        "A smaller transcription model needs less memory.": 'Un modèle de transcription plus petit demande moins de mémoire.',
        "Go on anyway": 'Continuer quand même',
        "Stopped before the computer ran out of memory. Close the apps that use the most memory, or choose a smaller model, then start again.": "Arrêté avant que l'ordinateur ne manque de mémoire. Fermez les applications qui en utilisent le plus, ou choisissez un modèle plus petit, puis recommencez."},
 "de": {"Not enough free memory": 'Zu wenig freier Speicher',
        "About %1 GB of memory are free on this computer, and this step needs about %2 GB. Close the apps that use the most memory (a browser with many tabs, another editor, a local model…), then « Check again ». Going on anyway may slow the computer down, or freeze it.": 'Auf diesem Rechner sind etwa %1 GB Speicher frei, und dieser Schritt braucht etwa %2 GB. Schließen Sie die Programme, die am meisten Speicher belegen (ein Browser mit vielen Tabs, ein anderes Schnittprogramm, ein lokales Modell…), dann « Erneut prüfen ». Trotzdem fortzufahren kann den Rechner verlangsamen oder einfrieren.',
        "The computer says its memory is under pressure. Close the apps that use the most memory (a browser with many tabs, another editor, a local model…), then « Check again ». Going on anyway may slow the computer down, or freeze it.": 'Der Rechner meldet, dass sein Speicher knapp wird. Schließen Sie die Programme, die am meisten Speicher belegen (ein Browser mit vielen Tabs, ein anderes Schnittprogramm, ein lokales Modell…), dann « Erneut prüfen ». Trotzdem fortzufahren kann den Rechner verlangsamen oder einfrieren.',
        "A smaller transcription model needs less memory.": 'Ein kleineres Transkriptionsmodell braucht weniger Speicher.',
        "Go on anyway": 'Trotzdem fortfahren',
        "Stopped before the computer ran out of memory. Close the apps that use the most memory, or choose a smaller model, then start again.": 'Angehalten, bevor dem Rechner der Speicher ausging. Schließen Sie die Programme, die am meisten Speicher belegen, oder wählen Sie ein kleineres Modell, und beginnen Sie erneut.'},
 "es": {"Not enough free memory": 'Poca memoria libre',
        "About %1 GB of memory are free on this computer, and this step needs about %2 GB. Close the apps that use the most memory (a browser with many tabs, another editor, a local model…), then « Check again ». Going on anyway may slow the computer down, or freeze it.": 'En este equipo hay unos %1 GB de memoria libres, y este paso necesita unos %2 GB. Cierre las aplicaciones que más memoria usan (un navegador con muchas pestañas, otro editor, un modelo local…) y luego « Comprobar de nuevo ». Continuar de todos modos puede ralentizar el equipo o bloquearlo.',
        "The computer says its memory is under pressure. Close the apps that use the most memory (a browser with many tabs, another editor, a local model…), then « Check again ». Going on anyway may slow the computer down, or freeze it.": 'El equipo indica que su memoria está bajo presión. Cierre las aplicaciones que más memoria usan (un navegador con muchas pestañas, otro editor, un modelo local…) y luego « Comprobar de nuevo ». Continuar de todos modos puede ralentizar el equipo o bloquearlo.',
        "A smaller transcription model needs less memory.": 'Un modelo de transcripción más pequeño necesita menos memoria.',
        "Go on anyway": 'Continuar de todos modos',
        "Stopped before the computer ran out of memory. Close the apps that use the most memory, or choose a smaller model, then start again.": 'Detenido antes de que el equipo se quedara sin memoria. Cierre las aplicaciones que más memoria usan, o elija un modelo más pequeño, y vuelva a empezar.'},
 "pt": {"Not enough free memory": 'Pouca memória livre',
        "About %1 GB of memory are free on this computer, and this step needs about %2 GB. Close the apps that use the most memory (a browser with many tabs, another editor, a local model…), then « Check again ». Going on anyway may slow the computer down, or freeze it.": 'Neste computador há cerca de %1 GB de memória livres, e este passo precisa de cerca de %2 GB. Feche as aplicações que usam mais memória (um navegador com muitos separadores, outro editor, um modelo local…) e depois « Verificar de novo ». Continuar mesmo assim pode tornar o computador lento ou bloqueá-lo.',
        "The computer says its memory is under pressure. Close the apps that use the most memory (a browser with many tabs, another editor, a local model…), then « Check again ». Going on anyway may slow the computer down, or freeze it.": 'O computador indica que a memória está sob pressão. Feche as aplicações que usam mais memória (um navegador com muitos separadores, outro editor, um modelo local…) e depois « Verificar de novo ». Continuar mesmo assim pode tornar o computador lento ou bloqueá-lo.',
        "A smaller transcription model needs less memory.": 'Um modelo de transcrição mais pequeno precisa de menos memória.',
        "Go on anyway": 'Continuar mesmo assim',
        "Stopped before the computer ran out of memory. Close the apps that use the most memory, or choose a smaller model, then start again.": 'Parado antes de o computador ficar sem memória. Feche as aplicações que usam mais memória, ou escolha um modelo mais pequeno, e recomece.'},
 "ru": {"Not enough free memory": 'Мало свободной памяти',
        "About %1 GB of memory are free on this computer, and this step needs about %2 GB. Close the apps that use the most memory (a browser with many tabs, another editor, a local model…), then « Check again ». Going on anyway may slow the computer down, or freeze it.": 'На этом компьютере свободно около %1 ГБ памяти, а этому шагу нужно около %2 ГБ. Закройте приложения, которые занимают больше всего памяти (браузер с множеством вкладок, другой редактор, локальную модель…), затем « Проверить снова ». Если всё же продолжить, компьютер может замедлиться или зависнуть.',
        "The computer says its memory is under pressure. Close the apps that use the most memory (a browser with many tabs, another editor, a local model…), then « Check again ». Going on anyway may slow the computer down, or freeze it.": 'Компьютер сообщает о нехватке памяти. Закройте приложения, которые занимают больше всего памяти (браузер с множеством вкладок, другой редактор, локальную модель…), затем « Проверить снова ». Если всё же продолжить, компьютер может замедлиться или зависнуть.',
        "A smaller transcription model needs less memory.": 'Модель транскрипции поменьше требует меньше памяти.',
        "Go on anyway": 'Всё же продолжить',
        "Stopped before the computer ran out of memory. Close the apps that use the most memory, or choose a smaller model, then start again.": 'Остановлено, пока у компьютера не закончилась память. Закройте приложения, которые занимают больше всего памяти, или выберите модель поменьше и начните снова.'},
}
for _code, _more in _TR_MEMORY.items():
    _TR.setdefault(_code, {}).update(_more)


# The spoken language: found by listening, named on the buttons that start a transcription,
# checked when chosen by hand. The names of the languages are the ones said inside a sentence.
_TR_SPOKEN = {
 "fr": {"recognised automatically": "reconnue automatiquement", "Open · language: %1": "Ouvrir · langue : %1",
        "Transcribe · language: %1": "Transcrire · langue : %1",
        "Start the transcription again · language: %1": "Recommencer la transcription · langue : %1",
        "Listening for the spoken language…": "Écoute de la langue parlée…",
        "language heard: %1": "langue entendue : %1", "language heard: %1 — chosen: %2": "langue entendue : %1 — choisie : %2",
        "Which language is spoken?": "Quelle langue est parlée ?",
        "Language heard: %1. Language chosen: %2.": "Langue entendue : %1. Langue choisie : %2.",
        "English": "anglais", "French": "français", "German": "allemand", "Spanish": "espagnol", "Italian": "italien",
        "Portuguese": "portugais", "Dutch": "néerlandais", "Russian": "russe", "Polish": "polonais", "Japanese": "japonais",
        "Chinese": "chinois"},
 "de": {"recognised automatically": "automatisch erkannt", "Open · language: %1": "Öffnen · Sprache: %1",
        "Transcribe · language: %1": "Transkribieren · Sprache: %1",
        "Start the transcription again · language: %1": "Transkription neu starten · Sprache: %1",
        "Listening for the spoken language…": "Die gesprochene Sprache wird erkannt…",
        "language heard: %1": "gehörte Sprache: %1", "language heard: %1 — chosen: %2": "gehörte Sprache: %1 — gewählt: %2",
        "Which language is spoken?": "Welche Sprache wird gesprochen?",
        "Language heard: %1. Language chosen: %2.": "Gehörte Sprache: %1. Gewählte Sprache: %2.",
        "English": "Englisch", "French": "Französisch", "German": "Deutsch", "Spanish": "Spanisch", "Italian": "Italienisch",
        "Portuguese": "Portugiesisch", "Dutch": "Niederländisch", "Russian": "Russisch", "Polish": "Polnisch", "Japanese": "Japanisch",
        "Chinese": "Chinesisch"},
 "es": {"recognised automatically": "reconocido automáticamente", "Open · language: %1": "Abrir · idioma: %1",
        "Transcribe · language: %1": "Transcribir · idioma: %1",
        "Start the transcription again · language: %1": "Reiniciar la transcripción · idioma: %1",
        "Listening for the spoken language…": "Escuchando el idioma hablado…",
        "language heard: %1": "idioma oído: %1", "language heard: %1 — chosen: %2": "idioma oído: %1 — elegido: %2",
        "Which language is spoken?": "¿Qué idioma se habla?",
        "Language heard: %1. Language chosen: %2.": "Idioma oído: %1. Idioma elegido: %2.",
        "English": "inglés", "French": "francés", "German": "alemán", "Spanish": "español", "Italian": "italiano",
        "Portuguese": "portugués", "Dutch": "neerlandés", "Russian": "ruso", "Polish": "polaco", "Japanese": "japonés",
        "Chinese": "chino"},
 "pt": {"recognised automatically": "reconhecida automaticamente", "Open · language: %1": "Abrir · língua: %1",
        "Transcribe · language: %1": "Transcrever · língua: %1",
        "Start the transcription again · language: %1": "Recomeçar a transcrição · língua: %1",
        "Listening for the spoken language…": "A ouvir a língua falada…",
        "language heard: %1": "língua ouvida: %1", "language heard: %1 — chosen: %2": "língua ouvida: %1 — escolhida: %2",
        "Which language is spoken?": "Que língua se fala?",
        "Language heard: %1. Language chosen: %2.": "Língua ouvida: %1. Língua escolhida: %2.",
        "English": "inglês", "French": "francês", "German": "alemão", "Spanish": "espanhol", "Italian": "italiano",
        "Portuguese": "português", "Dutch": "neerlandês", "Russian": "russo", "Polish": "polaco", "Japanese": "japonês",
        "Chinese": "chinês"},
 "ru": {"recognised automatically": "определяется автоматически", "Open · language: %1": "Открыть · язык: %1",
        "Transcribe · language: %1": "Расшифровать · язык: %1",
        "Start the transcription again · language: %1": "Начать расшифровку заново · язык: %1",
        "Listening for the spoken language…": "Определяем язык речи…",
        "language heard: %1": "услышанный язык: %1", "language heard: %1 — chosen: %2": "услышанный язык: %1 — выбран: %2",
        "Which language is spoken?": "На каком языке говорят?",
        "Language heard: %1. Language chosen: %2.": "Услышанный язык: %1. Выбранный язык: %2.",
        "English": "английский", "French": "французский", "German": "немецкий", "Spanish": "испанский", "Italian": "итальянский",
        "Portuguese": "португальский", "Dutch": "нидерландский", "Russian": "русский", "Polish": "польский", "Japanese": "японский",
        "Chinese": "китайский"},
}
for _code, _more in _TR_SPOKEN.items():
    _TR.setdefault(_code, {}).update(_more)

# the passages that look like ads
_TR_ADS = {
 "fr": {
  "Ask SponsorBlock which passages of a YouTube video are ads": "Demander à SponsorBlock quels passages d'une vidéo YouTube sont de la publicité",
  "SponsorBlock is asked with only part of a fingerprint of the video's address: it cannot tell which video you are watching. The passages it knows are proposed as cuts; nothing is cut until you say so.":
      "SponsorBlock n'est interrogé qu'avec une partie d'une empreinte de l'adresse de la vidéo : il ne peut pas savoir laquelle vous regardez. Les passages qu'il connaît sont proposés comme coupes ; rien n'est coupé sans votre accord.",
  "Proposed, not cut: tinted and underlined with dots on the page.": "Proposés, pas coupés : teintés et soulignés de pointillés sur la page.",
  "Cut them all": "Tout couper", "Every proposed passage is cut. Undo puts them back.": "Chaque passage proposé est coupé. Annuler les remet.",
  "Review": "Examiner", "One line per passage, to cut it or keep it": "Une ligne par passage, pour le couper ou le garder",
  "Dismiss": "Ignorer", "These passages stay in the edit and are no longer proposed.": "Ces passages restent dans le montage et ne sont plus proposés.",
  "Looks like an ad": "Ressemble à une publicité", "Self-promotion (SponsorBlock)": "Autopromotion (SponsorBlock)",
  "Reminder to subscribe (SponsorBlock)": "Rappel de s'abonner (SponsorBlock)", "Sponsor (SponsorBlock)": "Sponsor (SponsorBlock)",
  "%1 passages look like ads": "%1 passages ressemblent à de la publicité", "1 passage looks like an ad": "1 passage ressemble à de la publicité",
  "Hide the list": "Masquer la liste", "Show it on the page and play it": "Le montrer sur la page et l'écouter",
  "Cut": "Couper", "Cut this passage": "Couper ce passage", "Keep": "Garder",
  "This passage stays in the edit and is no longer proposed.": "Ce passage reste dans le montage et n'est plus proposé.",
 },
 "de": {
  "Ask SponsorBlock which passages of a YouTube video are ads": "SponsorBlock fragen, welche Stellen eines YouTube-Videos Werbung sind",
  "SponsorBlock is asked with only part of a fingerprint of the video's address: it cannot tell which video you are watching. The passages it knows are proposed as cuts; nothing is cut until you say so.":
      "SponsorBlock erhält nur einen Teil eines Fingerabdrucks der Videoadresse: Es kann nicht wissen, welches Video Sie ansehen. Die bekannten Stellen werden als Schnitte vorgeschlagen; geschnitten wird erst, wenn Sie es sagen.",
  "Proposed, not cut: tinted and underlined with dots on the page.": "Vorgeschlagen, nicht geschnitten: auf der Seite getönt und gepunktet unterstrichen.",
  "Cut them all": "Alle schneiden", "Every proposed passage is cut. Undo puts them back.": "Jede vorgeschlagene Stelle wird geschnitten. Rückgängig holt sie zurück.",
  "Review": "Durchsehen", "One line per passage, to cut it or keep it": "Eine Zeile pro Stelle, um sie zu schneiden oder zu behalten",
  "Dismiss": "Verwerfen", "These passages stay in the edit and are no longer proposed.": "Diese Stellen bleiben im Schnitt und werden nicht mehr vorgeschlagen.",
  "Looks like an ad": "Sieht nach Werbung aus", "Self-promotion (SponsorBlock)": "Eigenwerbung (SponsorBlock)",
  "Reminder to subscribe (SponsorBlock)": "Aufruf zum Abonnieren (SponsorBlock)", "Sponsor (SponsorBlock)": "Sponsor (SponsorBlock)",
  "%1 passages look like ads": "%1 Stellen sehen nach Werbung aus", "1 passage looks like an ad": "1 Stelle sieht nach Werbung aus",
  "Hide the list": "Liste ausblenden", "Show it on the page and play it": "Auf der Seite zeigen und abspielen",
  "Cut": "Schneiden", "Cut this passage": "Diese Stelle schneiden", "Keep": "Behalten",
  "This passage stays in the edit and is no longer proposed.": "Diese Stelle bleibt im Schnitt und wird nicht mehr vorgeschlagen.",
 },
 "es": {
  "Ask SponsorBlock which passages of a YouTube video are ads": "Preguntar a SponsorBlock qué pasajes de un vídeo de YouTube son publicidad",
  "SponsorBlock is asked with only part of a fingerprint of the video's address: it cannot tell which video you are watching. The passages it knows are proposed as cuts; nothing is cut until you say so.":
      "A SponsorBlock solo se le envía una parte de una huella de la dirección del vídeo: no puede saber qué vídeo está viendo. Los pasajes que conoce se proponen como cortes; no se corta nada hasta que usted lo diga.",
  "Proposed, not cut: tinted and underlined with dots on the page.": "Propuestos, no cortados: teñidos y subrayados con puntos en la página.",
  "Cut them all": "Cortarlos todos", "Every proposed passage is cut. Undo puts them back.": "Se corta cada pasaje propuesto. Deshacer los devuelve.",
  "Review": "Revisar", "One line per passage, to cut it or keep it": "Una línea por pasaje, para cortarlo o conservarlo",
  "Dismiss": "Descartar", "These passages stay in the edit and are no longer proposed.": "Estos pasajes quedan en el montaje y ya no se proponen.",
  "Looks like an ad": "Parece publicidad", "Self-promotion (SponsorBlock)": "Autopromoción (SponsorBlock)",
  "Reminder to subscribe (SponsorBlock)": "Recordatorio para suscribirse (SponsorBlock)", "Sponsor (SponsorBlock)": "Patrocinador (SponsorBlock)",
  "%1 passages look like ads": "%1 pasajes parecen publicidad", "1 passage looks like an ad": "1 pasaje parece publicidad",
  "Hide the list": "Ocultar la lista", "Show it on the page and play it": "Mostrarlo en la página y reproducirlo",
  "Cut": "Cortar", "Cut this passage": "Cortar este pasaje", "Keep": "Conservar",
  "This passage stays in the edit and is no longer proposed.": "Este pasaje queda en el montaje y ya no se propone.",
 },
 "pt": {
  "Ask SponsorBlock which passages of a YouTube video are ads": "Perguntar ao SponsorBlock quais trechos de um vídeo do YouTube são publicidade",
  "SponsorBlock is asked with only part of a fingerprint of the video's address: it cannot tell which video you are watching. The passages it knows are proposed as cuts; nothing is cut until you say so.":
      "O SponsorBlock recebe apenas parte de uma impressão digital do endereço do vídeo: não pode saber qual vídeo você está vendo. Os trechos que ele conhece são propostos como cortes; nada é cortado até você dizer.",
  "Proposed, not cut: tinted and underlined with dots on the page.": "Propostos, não cortados: tingidos e sublinhados com pontos na página.",
  "Cut them all": "Cortar todos", "Every proposed passage is cut. Undo puts them back.": "Cada trecho proposto é cortado. Desfazer os traz de volta.",
  "Review": "Revisar", "One line per passage, to cut it or keep it": "Uma linha por trecho, para cortá-lo ou mantê-lo",
  "Dismiss": "Descartar", "These passages stay in the edit and are no longer proposed.": "Estes trechos ficam na edição e não são mais propostos.",
  "Looks like an ad": "Parece publicidade", "Self-promotion (SponsorBlock)": "Autopromoção (SponsorBlock)",
  "Reminder to subscribe (SponsorBlock)": "Lembrete para se inscrever (SponsorBlock)", "Sponsor (SponsorBlock)": "Patrocinador (SponsorBlock)",
  "%1 passages look like ads": "%1 trechos parecem publicidade", "1 passage looks like an ad": "1 trecho parece publicidade",
  "Hide the list": "Ocultar a lista", "Show it on the page and play it": "Mostrá-lo na página e tocá-lo",
  "Cut": "Cortar", "Cut this passage": "Cortar este trecho", "Keep": "Manter",
  "This passage stays in the edit and is no longer proposed.": "Este trecho fica na edição e não é mais proposto.",
 },
 "ru": {
  "Ask SponsorBlock which passages of a YouTube video are ads": "Спрашивать SponsorBlock, какие фрагменты видео с YouTube — реклама",
  "SponsorBlock is asked with only part of a fingerprint of the video's address: it cannot tell which video you are watching. The passages it knows are proposed as cuts; nothing is cut until you say so.":
      "SponsorBlock получает лишь часть отпечатка адреса видео: он не может узнать, какое видео вы смотрите. Известные ему фрагменты предлагаются к вырезанию; ничего не вырезается без вашего согласия.",
  "Proposed, not cut: tinted and underlined with dots on the page.": "Предложено, но не вырезано: на странице выделено цветом и подчёркнуто точками.",
  "Cut them all": "Вырезать все", "Every proposed passage is cut. Undo puts them back.": "Все предложенные фрагменты вырезаются. «Отменить» вернёт их.",
  "Review": "Просмотреть", "One line per passage, to cut it or keep it": "По строке на фрагмент: вырезать или оставить",
  "Dismiss": "Отклонить", "These passages stay in the edit and are no longer proposed.": "Эти фрагменты остаются в монтаже и больше не предлагаются.",
  "Looks like an ad": "Похоже на рекламу", "Self-promotion (SponsorBlock)": "Самореклама (SponsorBlock)",
  "Reminder to subscribe (SponsorBlock)": "Призыв подписаться (SponsorBlock)", "Sponsor (SponsorBlock)": "Спонсор (SponsorBlock)",
  "%1 passages look like ads": "Похоже на рекламу — фрагментов: %1", "1 passage looks like an ad": "Один фрагмент похож на рекламу",
  "Hide the list": "Скрыть список", "Show it on the page and play it": "Показать на странице и воспроизвести",
  "Cut": "Вырезать", "Cut this passage": "Вырезать этот фрагмент", "Keep": "Оставить",
  "This passage stays in the edit and is no longer proposed.": "Этот фрагмент остаётся в монтаже и больше не предлагается.",
 },
}
for _code, _more in _TR_ADS.items():
    _TR.setdefault(_code, {}).update(_more)

# 1.12.1: the macOS build fetches a Python of its own for the toolkit
_TR_PY = {
 "fr": {"Fetching Python for the toolkit (once, 27 MB)…": "Récupération de Python pour la boîte à outils (une fois, 27 Mo)…"},
 "de": {"Fetching Python for the toolkit (once, 27 MB)…": "Python für das Toolkit wird geholt (einmalig, 27 MB)…"},
 "es": {"Fetching Python for the toolkit (once, 27 MB)…": "Descargando Python para el toolkit (una vez, 27 MB)…"},
 "pt": {"Fetching Python for the toolkit (once, 27 MB)…": "Baixando o Python para o toolkit (uma vez, 27 MB)…"},
 "ru": {"Fetching Python for the toolkit (once, 27 MB)…": "Загрузка Python для набора (один раз, 27 МБ)…"},
}
for _code, _more in _TR_PY.items():
    _TR.setdefault(_code, {}).update(_more)


def _lang():
    for var in ("LC_ALL", "LC_MESSAGES", "LANG"):
        v = os.environ.get(var)
        if v:
            return v[:2].lower()
    try:                    # Windows, and macOS opened from the Finder: no LANG at all
        if sys.platform == "darwin":
            # the language chosen in System Settings, not the region (an English Mac in Switzerland is fr_CH)
            ui = QtCore.QLocale.system().uiLanguages()
            if ui:
                return ui[0][:2].lower()
        return QtCore.QLocale.system().name()[:2].lower()
    except Exception:
        return "en"


_LANG = _lang()


def _(key, *args):
    s = _TR.get(_LANG, {}).get(key, key)
    for i, a in enumerate(args):
        s = s.replace("%" + str(i + 1), str(a))
    return s


# ------------------------------------------------------------------------------------------
# ffmpeg, probing, the sound
# ------------------------------------------------------------------------------------------

def _bundled_tool(name):
    """A tool shipped inside the Windows/macOS build (PyInstaller), if any."""
    base = getattr(sys, "_MEIPASS", None)
    if base:
        for cand in (os.path.join(base, name), os.path.join(base, name + ".exe"), os.path.join(base, "tools", name),
                     os.path.join(base, "tools", name + ".exe")):
            if os.path.exists(cand):
                return cand
    return None


def _own_tool(name):
    """A copy the app fetched for itself into its data folder (macOS: ffmpeg and ffprobe)."""
    for cand in (os.path.join(DATA_DIR, "bin", name), os.path.join(DATA_DIR, "bin", name + ".exe")):
        if os.path.isfile(cand):
            return cand
    return None


def ffmpeg_exe():
    found = shutil.which("ffmpeg") or _bundled_tool("ffmpeg") or _own_tool("ffmpeg")
    if found:
        return found
    try:
        import imageio_ffmpeg
        return imageio_ffmpeg.get_ffmpeg_exe()
    except Exception:
        return None


def ffprobe_exe():
    return shutil.which("ffprobe") or _bundled_tool("ffprobe") or _own_tool("ffprobe")


# Static builds for macOS on Apple silicon (the only Mac the app is built for), fetched once when
# the toolkit needs `ffmpeg` and `ffprobe` by name on the PATH (the bundle carries imageio's
# ffmpeg under another name, and no ffprobe). The page lists its builds; the newest zip is taken.
_SSL_CONTEXT = None


def https_open(req, timeout):
    """urlopen for the HTTPS downloads. A bundled Python (the macOS app) looks for the system's
    certificates in a folder of the machine it was built on, absent on the person's Mac, and
    then refuses every site ("unable to get local issuer certificate"): when the default
    context holds no certificate, those of certifi, carried in the bundle, are used instead."""
    global _SSL_CONTEXT
    import urllib.request
    if _SSL_CONTEXT is None:
        import ssl
        ctx = ssl.create_default_context()
        if not ctx.cert_store_stats().get("x509_ca"):
            try:
                import certifi
                ctx.load_verify_locations(cafile=certifi.where())
            except Exception:
                pass
        _SSL_CONTEXT = ctx
    return urllib.request.urlopen(req, timeout=timeout, context=_SSL_CONTEXT)


FFMPEG_MAC_PAGE = "https://ffmpeg.martin-riedl.de/"
FFMPEG_MAC_LINK = r'href="(/download/macos/arm64/[^"]+/%s\.zip)"'


# The toolkit was written against the ffmpeg of the Linux distributions (6, 7). On a Mac it is
# handed a small `ffmpeg` of the app's own, in front of the real one, that mends two things:
# - soxr (aresample=resampler=soxr:precision=28), which no ffmpeg for the Mac has, neither the
#   static builds nor Homebrew's: ffmpeg's own resampler does the same work at a high quality;
# - finaliser.py's measure `-map 0:a:0 -filter_complex ebur128=…`, refused since ffmpeg 8 (the
#   mapped stream no longer feeds an unlabeled pad): the same filter as `-af`, the same summary.
FFMPEG_WRAPPER = """#!/bin/bash
# Reader's Video Editor: the traduction toolkit's ffmpeg commands mended for this ffmpeg.
shopt -s extglob
SOXR=%d
real="%s"
mapped=0
for a in "$@"; do [ "$a" = "-map" ] && mapped=1; done
args=()
prev=
for a in "$@"; do
  if [ "$SOXR" = 0 ]; then
    a="${a//resampler=soxr:precision=+([0-9])/resampler=swr:filter_size=256:phase_shift=20:cutoff=0.97}"
    a="${a//resampler=soxr/resampler=swr}"
  fi
  if [ "$mapped" = 1 ] && [ "$prev" = "-filter_complex" ] && [[ "$a" == ebur128* ]] && [[ "$a" != *"["* ]]; then
    args[${#args[@]}-1]="-af"
  fi
  args+=("$a")
  prev="$a"
done
exec "$real" "${args[@]}"
"""


def ffmpeg_has_soxr(exe):
    try:
        r = subprocess.run([exe, "-hide_banner", "-buildconf"], capture_output=True, text=True, timeout=30, **_RUN_FLAGS)
        return "libsoxr" in (r.stdout + r.stderr)
    except (OSError, subprocess.TimeoutExpired):
        return False


def _fetch_mac_tool(name, target, page, progress, task):
    """One of martin-riedl.de's static builds for Apple silicon, unpacked to `target`."""
    import urllib.request
    import zipfile
    links = re.findall(FFMPEG_MAC_LINK % name, page)
    if not links:
        raise RuntimeError(_("%1 could not be fetched.", name))
    # a release (…/1789931890_9.0.2/…) rather than the nightly snapshot listed first
    link = next((l for l in links if re.search(r"/\d+_\d+\.\d+(\.\d+)?/", l)), links[0])
    progress(_("Fetching %1 (once)…", name))
    zpath = target + ".zip"
    req = urllib.request.Request(FFMPEG_MAC_PAGE.rstrip("/") + link, headers={"User-Agent": APP + "/" + VERSION})
    with https_open(req, timeout=300) as r, open(zpath, "wb") as f:
        while True:
            if task.get("cancelled"):
                raise Cancelled()
            chunk = r.read(1 << 16)
            if not chunk:
                break
            f.write(chunk)
    with zipfile.ZipFile(zpath) as z:
        member = next((m for m in z.namelist() if m.rstrip("/").split("/")[-1] == name), None)
        if member is None:
            raise RuntimeError(_("%1 could not be fetched.", name))
        with z.open(member) as src, open(target + ".part", "wb") as dst:
            shutil.copyfileobj(src, dst)
    os.chmod(target + ".part", 0o755)
    os.replace(target + ".part", target)
    os.unlink(zpath)


def ensure_ffmpeg_tools(progress, task):
    """ffmpeg and ffprobe reachable by name for the toolkit: the system's (Linux, Windows), or
    static builds fetched into the app's bin folder (macOS behind FFMPEG_WRAPPER, Windows from
    BtbN's GPL zip when missing). Returns the folder to put first on the PATH, or None."""
    if sys.platform != "darwin":
        if shutil.which("ffmpeg") and shutil.which("ffprobe"):
            return None
        own = os.path.join(DATA_DIR, "bin")
        if _own_tool("ffmpeg") and _own_tool("ffprobe"):
            return own
        if sys.platform == "win32":
            import urllib.request
            import zipfile
            os.makedirs(own, exist_ok=True)
            progress(_("Fetching %1 (once)…", "ffmpeg"))
            zpath = os.path.join(own, "ffmpeg-win64.zip")
            url = "https://github.com/BtbN/FFmpeg-Builds/releases/download/latest/ffmpeg-master-latest-win64-gpl.zip"
            req = urllib.request.Request(url, headers={"User-Agent": APP + "/" + VERSION})
            with https_open(req, timeout=300) as r, open(zpath, "wb") as f:
                while True:
                    if task.get("cancelled"):
                        raise Cancelled()
                    chunk = r.read(1 << 18)
                    if not chunk:
                        break
                    f.write(chunk)
            with zipfile.ZipFile(zpath) as z:
                for name in ("ffmpeg.exe", "ffprobe.exe"):
                    member = next((m for m in z.namelist() if m.endswith("/bin/" + name)), None)
                    if not member:
                        raise RuntimeError(_("%1 could not be fetched.", name))
                    target = os.path.join(own, name)
                    with z.open(member) as src, open(target + ".part", "wb") as dst:
                        shutil.copyfileobj(src, dst)
                    os.replace(target + ".part", target)
            os.unlink(zpath)
            return own
        raise RuntimeError(_("ffmpeg and ffprobe were not found on this computer: install ffmpeg."))
    own = os.path.join(DATA_DIR, "bin")
    os.makedirs(own, exist_ok=True)
    real, wrapper, probe = os.path.join(own, "ffmpeg-static"), os.path.join(own, "ffmpeg"), os.path.join(own, "ffprobe")
    # 1.12.0 and before kept the static build itself as bin/ffmpeg
    if os.path.isfile(wrapper) and not os.path.isfile(real):
        with open(wrapper, "rb") as f:
            if f.read(2) != b"#!":
                os.replace(wrapper, real)
    page = None
    for name, target in (("ffmpeg", real), ("ffprobe", probe)):
        if not os.path.isfile(target):
            if page is None:
                import urllib.request
                req = urllib.request.Request(FFMPEG_MAC_PAGE, headers={"User-Agent": APP + "/" + VERSION})
                with https_open(req, timeout=60) as r:
                    page = r.read().decode("utf-8", "replace")
            _fetch_mac_tool(name, target, page, progress, task)
    with open(wrapper + ".part", "w", encoding="utf-8") as f:
        f.write(FFMPEG_WRAPPER % (1 if ffmpeg_has_soxr(real) else 0, real.replace('"', '\\"')))
    os.chmod(wrapper + ".part", 0o755)
    os.replace(wrapper + ".part", wrapper)
    return own


_RUN_FLAGS = {"creationflags": 0x08000000} if sys.platform == "win32" else {}   # no console window on Windows


def _popen_group_flags():
    """Spawn background tools in their own process group so Stop / closeEvent kills their whole tree."""
    if sys.platform == "win32":
        return {"creationflags": 0x08000000 | 0x00000200}
    return {"start_new_session": True}


def _kill_proc(proc):
    if not proc:
        return
    if sys.platform == "win32":
        try:
            subprocess.run(["taskkill", "/F", "/T", "/PID", str(proc.pid)],
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=5, **_RUN_FLAGS)
        except Exception:
            pass
        try:
            proc.kill()
        except OSError:
            pass
    else:
        try:
            os.killpg(os.getpgid(proc.pid), 9)
        except OSError:
            try:
                proc.kill()
            except OSError:
                pass


# ------------------------------------------------------------------------------------------
# A video from an address: YouTube, X (Twitter) and the other sites yt-dlp knows. The app keeps
# its own copy of the standalone yt-dlp in the data folder (fetched once, 40 MB) and lets it
# update itself once a day: the sites change every few weeks and yt-dlp follows. A yt-dlp the
# system has is not used while the app can have its own: nobody keeps that one up to date.
# ------------------------------------------------------------------------------------------

BIN_DIR = os.path.join(DATA_DIR, "bin")
YTDLP_RELEASES = "https://github.com/yt-dlp/yt-dlp/releases/latest/download/"
YTDLP_CHECK_EVERY = 24 * 3600
YTDLP_FORMAT = ("bv*[width<=1920][height<=1080][ext=mp4]+ba[ext=m4a]/"
                "bv*[width<=1080][height<=1920][ext=mp4]+ba[ext=m4a]/"
                "bv*[width<=1920][height<=1080]+ba/"
                "bv*[width<=1080][height<=1920]+ba/"
                "b[width<=1920][height<=1080]/b[width<=1080][height<=1920]/b")


def _ytdlp_asset():
    """The yt-dlp release file for this machine (a standalone build that updates itself)."""
    if sys.platform == "win32":
        return "yt-dlp.exe"
    if sys.platform == "darwin":
        return "yt-dlp_macos"
    return "yt-dlp_linux_aarch64" if platform.machine().lower() in ("aarch64", "arm64") else "yt-dlp_linux"


def ytdlp_managed():
    return os.path.join(BIN_DIR, "yt-dlp.exe" if sys.platform == "win32" else "yt-dlp")


def ytdlp_exe():
    """The app's own yt-dlp, or None while it has not been fetched."""
    managed = ytdlp_managed()
    return managed if os.path.exists(managed) else None


def is_url(text):
    return bool(re.match(r"^https?://\S+$", (text or "").strip()))


def fetch_ytdlp(progress, cancelled):
    """Downloads the standalone yt-dlp into the data folder. Afterwards it updates itself."""
    import urllib.request
    os.makedirs(BIN_DIR, exist_ok=True)
    target = ytdlp_managed()
    part = target + ".part"
    req = urllib.request.Request(YTDLP_RELEASES + _ytdlp_asset(), headers={"User-Agent": APP + "/" + VERSION})
    with https_open(req, timeout=60) as r, open(part, "wb") as f:
        total = int(r.headers.get("Content-Length") or 0)
        got = 0
        while True:
            if cancelled():
                raise Cancelled()
            chunk = r.read(256 * 1024)
            if not chunk:
                break
            f.write(chunk)
            got += len(chunk)
            progress(got / total if total else 0.0)
    os.chmod(part, 0o755)
    os.replace(part, target)
    write_json(os.path.join(BIN_DIR, "yt-dlp-checked.json"), {"time": time.time()})
    return target


def _ytdlp_mark(exe):
    """What tells one copy of the binary from the next: `-U` replaces the file."""
    try:
        st = os.stat(exe)
        return st.st_size, st.st_mtime_ns
    except OSError:
        return None


def update_ytdlp(exe, progress, force=False):
    """`yt-dlp -U` on the app's copy, at most once a day — or now, with `force`, when a site has
    just turned a download away. Returns whether a newer yt-dlp came. A failure (no network) is
    not an error."""
    if exe != ytdlp_managed():
        return False
    stamp = os.path.join(BIN_DIR, "yt-dlp-checked.json")
    last = (read_json(stamp, {}) or {}).get("time", 0)
    if not force and time.time() - last < YTDLP_CHECK_EVERY:
        return False
    progress()
    before = _ytdlp_mark(exe)
    try:
        done = subprocess.run([exe, "-U"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=600, **_RUN_FLAGS)
    except (OSError, subprocess.TimeoutExpired):
        return False
    if done.returncode == 0:      # written down only after a real answer: otherwise the next download asks again
        write_json(stamp, {"time": time.time()})
    return _ytdlp_mark(exe) != before


def downloads_dir():
    """Where the fetched videos land: the Videos folder, in a folder of the app."""
    base = QtCore.QStandardPaths.writableLocation(QtCore.QStandardPaths.MoviesLocation)
    if not base:
        base = os.path.join(DATA_DIR, "downloads")
    folder = os.path.join(base, "Reader's Video Editor")
    os.makedirs(folder, exist_ok=True)
    return folder


def _sub_lang(path, stem):
    """'name.fr.srt' beside 'name' → 'fr'; '' when the file carries no language."""
    name = Path(path).name
    if not name.startswith(stem + "."):
        return ""
    return name[len(stem) + 1:-4]


def download_media(task, exe, url, folder, language, progress):
    """Fetches the video (MP4, 1080p on the shorter side at most) and its subtitles in the wanted
    language, if the site has them; returns (media path, srt path or None). The files land in
    `folder` under the video's title; what the site added for other languages is dropped."""
    work = Path(folder) / (".part-" + format(int(time.time() * 1000), "x"))
    work.mkdir(parents=True, exist_ok=True)
    sub_langs = f"{language},{language}-*" if language else "all,-live_chat"
    cmd = [exe, "--no-playlist", "--newline", "--no-colors", "-f", YTDLP_FORMAT, "--merge-output-format", "mp4",
           "--write-subs", "--sub-langs", sub_langs, "--sub-format", "srt/best", "--convert-subs", "srt",
           "--write-info-json", "--windows-filenames", "-o", str(work / "%(title).120B [%(id)s].%(ext)s")]
    ff = ffmpeg_exe()
    if ff:
        cmd += ["--ffmpeg-location", ff]
    cmd.append(url)
    tail = []
    proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, errors="replace", **_popen_group_flags())
    task["proc"] = proc
    try:
        for line in proc.stdout:
            if task.get("cancelled"):
                _kill_proc(proc)
                break
            line = line.rstrip()
            tail = (tail + [line])[-12:]
            m = re.match(r"\[download\]\s+([\d.]+)%", line)
            if m:
                progress(float(m.group(1)) / 100, _("Downloading… %1 %", int(float(m.group(1)))))
            elif line.startswith("[Merger]"):
                progress(1.0, _("Joining the picture and the sound…"))
            elif line.startswith("[download] Destination:") or line.startswith("[info]"):
                progress(0.0, _("Downloading…"))
        proc.wait()
    finally:
        if proc.stdout:
            proc.stdout.close()
        task["proc"] = None
    if task.get("cancelled"):
        shutil.rmtree(work, ignore_errors=True)
        raise Cancelled()
    files = list(work.iterdir())
    has_part = any(f.name.endswith(".part") or f.name.endswith(".ytdl") for f in files)
    media = max((f for f in files if f.suffix.lower() in EXT_VIDEO | EXT_AUDIO), key=lambda f: f.stat().st_size, default=None)
    # Keep an already-merged MP4 if yt-dlp only exited non-zero because a subtitle track hit HTTP 429
    if proc.returncode != 0 and (media is None or has_part or media.stat().st_size == 0):
        shutil.rmtree(work, ignore_errors=True)
        errors = [l for l in tail if l.startswith("ERROR:")]
        raise RuntimeError(_("The download failed: %1", (errors[-1] if errors else " ".join(tail))[:400]))
    if media is None:
        shutil.rmtree(work, ignore_errors=True)
        raise RuntimeError(_("The download failed: %1", _("no video in the answer")))
    info = next((read_json(f, {}) for f in files if f.name.endswith(".info.json")), {}) or {}
    wanted = (language or (info.get("language") or "")).lower()
    stem = media.stem
    srt = None
    if wanted:
        subs = [f for f in files if f.suffix == ".srt"]
        srt = next((f for f in subs if _sub_lang(f, stem).lower() == wanted), None) or \
              next((f for f in subs if _sub_lang(f, stem).lower().startswith(wanted + "-")), None)
    final = Path(folder) / media.name
    os.replace(media, final)
    stale_srt = final.with_suffix(".srt")
    final_srt = None
    if srt is not None:
        final_srt = stale_srt
        os.replace(srt, final_srt)
    elif stale_srt.exists():
        try:
            stale_srt.unlink()
        except OSError:
            pass
    shutil.rmtree(work, ignore_errors=True)
    return str(final), (str(final_srt) if final_srt else None)


def _parse_rate(raw):
    try:
        num, den = (raw or "0/1").split("/")
        return float(num) / float(den) if float(den) else 0.0
    except (ValueError, ZeroDivisionError):
        return 0.0


def _pick_fps(r_fps, avg_fps=0.0):
    if 1.0 <= avg_fps <= 120.0:
        if not (1.0 <= r_fps <= 120.0) or abs(r_fps - avg_fps) > 1.0:
            return round(avg_fps, 3)
        return round(r_fps, 3)
    if 1.0 <= r_fps <= 120.0:
        return round(r_fps, 3)
    cand = avg_fps if avg_fps > 0 else r_fps
    return round(min(120.0, max(1.0, cand)), 3) if cand > 0 else 30.0


def _stream_rotation(s):
    rot = 0.0
    try:
        if (s.get("tags") or {}).get("rotate") is not None:
            rot = float(s["tags"]["rotate"])
    except (TypeError, ValueError):
        pass
    for sd in s.get("side_data_list") or []:
        if isinstance(sd, dict) and sd.get("rotation") is not None:
            try:
                rot = float(sd["rotation"])
            except (TypeError, ValueError):
                pass
    return rot


def probe(path):
    """{type, duration, video:{codec, width, height, fps}, audio:{codec, rate, channels}} or {}."""
    fp = ffprobe_exe()
    if fp:
        cmd = [fp, "-v", "error", "-show_entries",
               "format=duration:stream=codec_type,codec_name,width,height,r_frame_rate,avg_frame_rate,sample_rate,channels:"
               "stream_disposition=attached_pic:stream_tags=rotate:stream_side_data=rotation",
               "-of", "json", path]
        try:
            r = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=60, **_RUN_FLAGS)
            raw = json.loads(r.stdout or "{}")
        except (OSError, ValueError, subprocess.TimeoutExpired):
            raw = {}
        video = audio = None
        for s in raw.get("streams", []):
            kind = s.get("codec_type")
            if kind == "video" and video is None:
                if (s.get("disposition") or {}).get("attached_pic"):
                    continue
                fps = _pick_fps(_parse_rate(s.get("r_frame_rate")), _parse_rate(s.get("avg_frame_rate")))
                w, h = int(s.get("width") or 0), int(s.get("height") or 0)
                if int(round(abs(_stream_rotation(s)))) % 180 == 90:
                    w, h = h, w
                video = {"codec": s.get("codec_name", ""), "width": w, "height": h, "fps": fps}
            elif kind == "audio" and audio is None:
                audio = {"codec": s.get("codec_name", ""), "rate": int(s.get("sample_rate") or 0) or 48000,
                         "channels": int(s.get("channels") or 0) or 2}
        try:
            duration = float(raw.get("format", {}).get("duration") or 0)
        except ValueError:
            duration = 0.0
        if audio is None and video is None:
            return {}
        return {"type": "video" if video else "audio", "duration": duration, "video": video, "audio": audio}
    # No ffprobe (a bundle with only ffmpeg): ffmpeg's own description of the file
    ff = ffmpeg_exe()
    if not ff:
        return {}
    try:
        r = subprocess.run([ff, "-nostdin", "-hide_banner", "-i", path], capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=60, **_RUN_FLAGS)
        out = r.stderr
    except (OSError, subprocess.TimeoutExpired):
        return {}
    m = re.search(r"Duration: (\d+):(\d+):(\d+(?:\.\d+)?)", out)
    duration = int(m.group(1)) * 3600 + int(m.group(2)) * 60 + float(m.group(3)) if m else 0.0
    video = audio = None
    in_video = False
    rot_applied = False
    for line in out.splitlines():
        if "Stream #" in line:
            in_video = False
            if ": Video:" in line and video is None and "attached pic" not in line:
                codec = re.search(r"Video: (\w+)", line)
                size = re.search(r"(\d{2,5})x(\d{2,5})", line)
                fps = re.search(r"([\d.]+) fps", line)
                tbr = re.search(r"([\d.]+) tbr", line)
                raw_fps = float(fps.group(1)) if fps else 0.0
                tbr_fps = float(tbr.group(1)) if tbr else 0.0
                video = {"codec": codec.group(1) if codec else "", "width": int(size.group(1)) if size else 0,
                         "height": int(size.group(2)) if size else 0, "fps": _pick_fps(tbr_fps or raw_fps, raw_fps)}
                in_video = True
            elif ": Audio:" in line and audio is None:
                codec = re.search(r"Audio: (\w+)", line)
                rate = re.search(r"(\d+) Hz", line)
                ch = 1 if "mono" in line else 2
                m2 = re.search(r"(\d+) channels", line)
                if m2:
                    ch = int(m2.group(1))
                audio = {"codec": codec.group(1) if codec else "", "rate": int(rate.group(1)) if rate else 48000, "channels": ch}
        elif in_video and video is not None and not rot_applied:
            mrot = re.search(r"displaymatrix:\s*rotation of\s*(-?[\d.]+)\s*degrees", line) or re.search(r"^\s*rotate\s*:\s*(-?[\d.]+)", line)
            if mrot:
                if int(round(abs(float(mrot.group(1))))) % 180 == 90:
                    video["width"], video["height"] = video["height"], video["width"]
                rot_applied = True
    if audio is None and video is None:
        return {}
    return {"type": "video" if video else "audio", "duration": duration, "video": video, "audio": audio}


def extract_audio(source, wav, duration=0.0, has_audio=True):
    """The sound of the file as 16 kHz mono WAV (the same one the transcription hears). When a
    video has no audio stream at all (silent B-roll opened with subtitles), writes silent 16 kHz WAV."""
    wav = Path(wav)
    if wav.exists():
        return
    tmp = wav.with_name(f"audio16k.{os.getpid()}.{threading.get_ident()}.tmp.wav")
    if not has_audio:
        import soundfile as sf
        frames = max(1600, int(round(max(0.1, duration) * 16000)))
        with sf.SoundFile(str(tmp), "w", samplerate=16000, channels=1, subtype="PCM_16", format="WAV") as dst:
            rem = frames
            zeros = np.zeros(min(rem, 160000), dtype=np.float32)
            while rem > 0:
                step = min(rem, len(zeros))
                dst.write(zeros[:step])
                rem -= step
        os.replace(tmp, wav)
        return
    r = subprocess.run([ffmpeg_exe(), "-nostdin", "-y", "-v", "error", "-i", source, "-vn", "-acodec", "pcm_s16le",
                        "-ar", "16000", "-ac", "1", str(tmp)], capture_output=True, text=True, encoding="utf-8", errors="replace", **_RUN_FLAGS)
    if r.returncode != 0 or not tmp.exists():
        if tmp.exists():
            try:
                tmp.unlink()
            except OSError:
                pass
        raise RuntimeError(_("This file cannot be read."))
    os.replace(tmp, wav)


def listening_copy(source, folder):
    """The file the window plays. An MP3 is played from an AAC copy (made once, in the project
    folder), as monter.py does: seeking in an MP3 of variable bitrate lands by estimate, seconds
    away on a long file, so a click on a word or the preview of the edit would miss it. Both
    copies come from ffmpeg's decoding, the one the cuts are measured on."""
    if Path(source).suffix.lower() != ".mp3":
        return source
    copy = Path(folder) / "listening.m4a"
    try:
        if copy.exists() and copy.stat().st_mtime >= Path(source).stat().st_mtime:
            return str(copy)
    except OSError:
        pass
    tmp = copy.with_name(f"listening.{os.getpid()}.{threading.get_ident()}.tmp.m4a")
    r = subprocess.run([ffmpeg_exe(), "-nostdin", "-y", "-v", "error", "-i", source, "-vn", "-map", "0:a:0", "-c:a", "aac",
                        "-b:a", "160k", "-aac_pns", "0", "-movflags", "+faststart", str(tmp)],
                       capture_output=True, text=True, encoding="utf-8", errors="replace", **_RUN_FLAGS)
    if r.returncode != 0 or not tmp.exists():
        if tmp.exists():
            try:
                tmp.unlink()
            except OSError:
                pass
        return source
    try:
        os.replace(tmp, copy)
    except OSError:
        if tmp.exists():
            try:
                tmp.unlink()
            except OSError:
                pass
        return str(copy) if copy.exists() else source
    return str(copy)


def read_wav(path):
    import soundfile as sf
    x, sr = sf.read(str(path), dtype="float32", always_2d=True)
    return x.mean(axis=1), sr


# ------------------------------------------------------------------------------------------
# Tokens: [text, start, end, sentence]; text None = a passage without words
# ------------------------------------------------------------------------------------------

def tokens_from_words(words, duration):
    prev = 0.0
    for w in words:
        w[1] = max(w[1], prev)
        prev = w[1]
    for i, w in enumerate(words):
        w[2] = max(w[2], w[1] + 0.01)
        if i + 1 < len(words) and w[2] > words[i + 1][1]:
            w[2] = max(w[1], words[i + 1][1])
    if duration > 0:
        for w in words:
            w[1] = min(w[1], duration)
            w[2] = min(w[2], duration)
    tokens, cursor = [], 0.0
    for w in words:
        if w[1] - cursor >= PAUSE_GAP:
            tokens.append([None, round(cursor, 3), round(w[1], 3), -1])
        tokens.append([w[0], round(w[1], 3), round(w[2], 3), w[3]])
        cursor = w[2]
    if duration - cursor >= PAUSE_GAP:
        tokens.append([None, round(cursor, 3), round(duration, 3), -1])
    return place_edges(tokens, duration)


def place_edges(tokens, duration):
    if tokens and tokens[0][0] is not None and tokens[0][1] >= EDGE_GAP:
        tokens = [[None, 0.0, tokens[0][1], -1]] + tokens
    if tokens and tokens[-1][0] is not None and duration - tokens[-1][2] >= EDGE_GAP:
        tokens = tokens + [[None, tokens[-1][2], round(duration, 3), -1]]
    return tokens


def read_srt(path):
    """SRT (or the cue lines of a WebVTT) → [(start, end, text)]."""
    try:
        raw = Path(path).read_text(encoding="utf-8-sig", errors="replace")
    except OSError:
        return []
    stamp = r"(\d+):(\d\d):(\d\d)[,.](\d{1,3})"
    cues = []
    for block in re.split(r"\n\s*\n", raw.replace("\r", "")):
        m = re.search(stamp + r"\s*-->\s*" + stamp + r"[^\n]*\n(.*)", block, re.S)
        if not m:
            continue
        g = m.groups()
        start = int(g[0]) * 3600 + int(g[1]) * 60 + int(g[2]) + int(g[3].ljust(3, "0")) / 1000
        end = int(g[4]) * 3600 + int(g[5]) * 60 + int(g[6]) + int(g[7].ljust(3, "0")) / 1000
        text = " ".join(re.sub(r"</?(?:[biu]|font\b[^>]*)>|\{\\[^}]*\}", "", g[8], flags=re.I).split())
        if text and end > start:
            cues.append((start, end, text))
    cues.sort()
    return cues


def srt_language(path):
    """'talk.fr.srt' → 'fr': the language a subtitle file names before its extension, '' without one."""
    parts = Path(path).name.lower().split(".")
    code = re.split(r"[-_]", parts[-2])[0] if len(parts) >= 3 else ""
    return code if code and any(code == c for c, _n in LANGUAGES) else ""


def media_beside(srt):
    """The video or the recording a subtitle file goes with: same name beside it ('talk.mp4' for
    'talk.srt' or 'talk.fr.srt'), None when there is none."""
    p = Path(srt)
    stems = [p.stem] + ([p.stem.rsplit(".", 1)[0]] if srt_language(srt) else [])
    try:
        files = sorted(f for f in p.parent.iterdir() if f.is_file() and f.suffix.lower() in EXT_VIDEO | EXT_AUDIO)
    except OSError:
        return None
    for stem in stems:
        for kinds in (EXT_VIDEO, EXT_AUDIO):
            found = next((f for f in files if f.stem == stem and f.suffix.lower() in kinds), None)
            if found:
                return str(found)
    return None


def voice_threshold(x, sr):
    """The level above which a recording speaks, from the whole of it: a little above its room
    (the quietest tenth of its 10 ms levels), never under 3 % of its loud passages nor over a
    quarter of them. In a real room the pauses of a voice are far from silent: measured against
    the loud passages alone, they were taken for speech and the text came out without pauses."""
    step = max(1, int(sr * 0.010))
    n = len(x) // step
    if n < 5:
        return None
    e = np.sqrt((x[:n * step].reshape(n, step) ** 2).mean(axis=1))
    e = e[e > 1e-5]
    if len(e) < 5:
        return None
    loud, room = float(np.percentile(e, 95)), float(np.percentile(e, 10))
    return min(max(loud * 0.03, room * 10 ** (VOICE_OVER_ROOM_DB / 20.0), 1e-4), max(loud * 0.25, 1e-4))


def speech_moments(x, sr, threshold=None):
    """A voice alone → [[start, end], …]: when it speaks, between its pauses. `threshold`: the
    level found for the whole recording (voice_threshold); without it, 3 % of this passage's loud."""
    total = len(x) / float(sr)
    step = max(1, int(sr * 0.010))
    n = len(x) // step
    if n < 5:
        return [[0.0, total]]
    e = np.sqrt((x[:n * step].reshape(n, step) ** 2).mean(axis=1))
    loud = float(np.percentile(e, 95))
    if loud <= 1e-5:
        return [[0.0, total]]
    speaking = e > (threshold or max(loud * 0.03, 1e-4))
    if not speaking.any():
        return [[0.0, total]]
    moments, start = [], None
    for i in range(n + 1):
        on = i < n and bool(speaking[i])
        if on and start is None:
            start = i
        elif not on and start is not None:
            a, b = start * step / sr, i * step / sr
            if moments and a - moments[-1][1] < PAUSE_SPEECH:
                moments[-1][1] = b
            elif b - a >= 0.03 or not moments:
                moments.append([a, b])
            start = None
    return moments or [[0.0, total]]


def _is_cjk(ch):
    cp = ord(ch)
    return (0x3001 <= cp <= 0x30FF or 0x3400 <= cp <= 0x4DBF or 0x4E00 <= cp <= 0x9FFF
            or 0xF900 <= cp <= 0xFAFF or 0xFF01 <= cp <= 0xFF60)


def _join_words(words):
    if not words:
        return ""
    out = [words[0]]
    for w in words[1:]:
        prev = out[-1]
        if prev and w and _is_cjk(prev[-1]) and _is_cjk(w[0]):
            out.append(w)
        else:
            out.append(" " + w)
    return "".join(out)


def _split_cjk_chunk(chunk):
    """Splits an unspaced CJK chunk into short highlightable words while keeping non-CJK runs intact."""
    if not any(_is_cjk(c) for c in chunk):
        return [chunk]
    out, buf, mode = [], "", None
    openers = "«“([¿¡「『（【"
    trailers = set(PUNCTUATION + CLOSERS.strip())
    for ch in chunk:
        if ch in openers:
            if buf:
                out.append(buf)
                buf, mode = "", None
            buf += ch
            mode = "open"
        elif ch in trailers:
            if buf:
                buf += ch
            elif out:
                out[-1] += ch
            else:
                buf = ch
        elif _is_cjk(ch):
            if mode == "latin" and buf:
                out.append(buf)
                buf = ""
            buf += ch
            mode = "cjk"
            # two CJK characters form a natural rhythmic unit when unspaced
            cjk_count = sum(1 for c in buf if _is_cjk(c) and c not in openers and c not in trailers)
            if cjk_count >= 2:
                out.append(buf)
                buf, mode = "", None
        else:
            if mode == "cjk" and buf:
                out.append(buf)
                buf = ""
            buf += ch
            mode = "latin"
    if buf:
        if all(c in trailers for c in buf) and out:
            out[-1] += buf
        else:
            out.append(buf)
    return out or [chunk]


def words_of(text):
    """The words of a text; a punctuation mark standing alone stays with its word, and unspaced
    Japanese/Chinese lines break into short units so they can be placed, wrapped and highlighted."""
    words, opening = [], ""
    for raw in text.split():
        for m in _split_cjk_chunk(raw):
            if not any(c.isalnum() or _is_cjk(c) for c in m):
                if m[0] in "«“([¿¡「『（【" or not words:
                    opening += m + " "
                else:
                    words[-1] += " " + m
                continue
            words.append(opening + m)
            opening = ""
    return words


def _strength(word):
    bare = word.rstrip(CLOSERS)
    if bare and bare[-1] in SENTENCE_END:
        return 2
    return 1 if bare and bare[-1] in PUNCTUATION else 0


def _spread(words, weights, moments):
    spoken = sum(b - a for a, b in moments)
    total = float(sum(weights))
    if spoken <= 0 or total <= 0:
        return []

    def instant(position, word_end):
        left = position
        for k, (a, b) in enumerate(moments):
            length = b - a
            if left < length or (word_end and left <= length + 1e-9) or k == len(moments) - 1:
                return a + min(max(left, 0.0), length)
            left -= length
        return moments[-1][1]

    placed, cum = [], 0.0
    for word, w in zip(words, weights):
        d = instant(cum / total * spoken, False)
        cum += w
        f = instant(cum / total * spoken, True)
        placed.append([word, d, max(f, d)])
    return placed


def spread_words(words, moments):
    """Places the words of a text on the moments the voice speaks: each word gets a share of the
    spoken time by its length; the voice's pauses go to the nearest punctuation marks."""
    moments = [[a, b] for a, b in moments if b > a]
    if not words or not moments:
        return []
    weights = [len(m) + 1 for m in words]
    total = float(sum(weights))
    spoken = sum(b - a for a, b in moments)
    borders, cum = [], 0.0
    for k in range(1, len(words)):
        cum += weights[k - 1]
        force = _strength(words[k - 1])
        if force:
            borders.append((k, cum / total * spoken, force))
    pauses, cum = [], 0.0
    for j in range(len(moments) - 1):
        cum += moments[j][1] - moments[j][0]
        length = moments[j + 1][0] - moments[j][1]
        if length >= PAUSE_MARK:
            pauses.append((length, j, cum))
    pauses.sort(reverse=True)
    tolerance = max(1.0, 0.2 * spoken)
    marks = []
    for _, j, position in pauses:
        best = None
        for k, expected, force in borders:
            gap = abs(expected - position)
            if gap > tolerance or any(k == k2 or (k < k2) != (j < j2) for k2, j2 in marks):
                continue
            score = gap + (0.0 if force == 2 else 0.6)
            if best is None or score < best[0]:
                best = (score, k)
        if best:
            marks.append((best[1], j))
    marks.sort()
    placed, k0, j0 = [], 0, 0
    for k, j in marks + [(len(words), len(moments) - 1)]:
        placed += _spread(words[k0:k], weights[k0:k], moments[j0:j + 1])
        k0, j0 = k, j + 1
    return placed


VOICE_OVER_ROOM_DB = 12.0    # a voice speaks from this much above the room of its recording
SRT_SENTENCE_WORDS = 60     # subtitles with fewer sentence ends than one per 60 words are taken as unpunctuated


def tokens_from_srt(cues, wav, duration):
    """Subtitle cues → tokens: the words of each cue spread over the moments the voice speaks
    inside the cue (measured in the sound), the ends of sentences on its pauses."""
    x, sr = read_wav(wav)
    # Sentences end where the text says so, as in a transcription: a cue that stops in the middle
    # of a sentence does not end it (the paragraphs of the page would break there at the first
    # pause). Subtitles written without punctuation have nothing else: there each cue is one.
    texts = [words_of(text) for _start, _end, text in cues]
    count = sum(len(ws) for ws in texts)
    punctuated = sum(1 for ws in texts for w in ws if _strength(w) == 2) * SRT_SENTENCE_WORDS >= count
    words, sentence, since = [], 0, 0      # since: the words written since the last end of a sentence
    level = voice_threshold(x, sr)
    for (start, end, _text), ws in zip(cues, texts):
        a, b = max(0, int(start * sr)), min(len(x), int(end * sr))
        moments = [[start + m0, start + m1] for m0, m1 in speech_moments(x[a:b], sr, level)] if b - a > sr // 10 else [[start, end]]
        ended = False
        for w, d, f in spread_words(ws, moments):
            words.append([w, d, f, sentence])
            ended = _strength(w) == 2
            since = 0 if ended else since + 1
            if ended:
                sentence += 1
        # a long stretch without a full stop in a punctuated text: the end of a cue is one there too
        if not ended and (not punctuated or since >= SRT_SENTENCE_WORDS):
            sentence += 1
            since = 0
    return tokens_from_words(breathe(words), duration)


def breathe(words):
    """Words placed from subtitles → the same, with the breath the page's paragraphs need. A
    transcription hears a pause after nearly every sentence; subtitles only give the pauses the
    sound lets one measure, and a speaker over music or in a noisy room gives none: the page was
    one block. Where the paragraph rule (starts_paragraph) has 900 characters written and a
    sentence ends without a measured pause, the estimated end of its last word is drawn back to
    leave the 0.25 s the rule asks for (never more than 60 % of the word, the rest taken from the
    start of the next one): the paragraphs then are those of a transcription of a fast speaker."""
    chars, need = 0, 0.25
    for i, w in enumerate(words):
        if i:
            prev = words[i - 1]
            gap, new_sentence = max(0.0, w[1] - prev[2]), w[3] != prev[3]
            if new_sentence and chars >= 900 and gap < need:
                prev[2] -= min(need - gap, 0.6 * (prev[2] - prev[1]))
                w[1] += min(max(0.0, need + 0.001 - (w[1] - prev[2])), 0.6 * (w[2] - w[1]))
                gap = w[1] - prev[2]
            if gap >= PAUSE_GAP or starts_paragraph(gap, new_sentence, chars):
                chars = 0
        chars += len(w[0]) + 1
    return words


# ------------------------------------------------------------------------------------------
# Transcription on this computer (faster-whisper, CPU)
# ------------------------------------------------------------------------------------------

VENV_DIR = os.path.join(DATA_DIR, "venv")


def _venv_python():
    return os.path.join(VENV_DIR, "Scripts", "python.exe") if sys.platform == "win32" else os.path.join(VENV_DIR, "bin", "python")


def _venv_site():
    if sys.platform == "win32":
        d = os.path.join(VENV_DIR, "Lib", "site-packages")
        return d if os.path.isdir(d) else None
    lib = os.path.join(VENV_DIR, "lib")
    if not os.path.isdir(lib):
        return None
    for name in sorted(os.listdir(lib)):
        d = os.path.join(lib, name, "site-packages")
        if os.path.isdir(d):
            return d
    return None


def whisper_available():
    """faster-whisper from the Python at hand, or from the copy the app installed for itself."""
    try:
        import faster_whisper  # noqa: F401
        return True
    except Exception:
        pass
    site = _venv_site()
    if site and site not in sys.path:
        sys.path.append(site)
        try:
            import faster_whisper  # noqa: F401
            return True
        except Exception:
            sys.path.remove(site)
    return False


def install_whisper(progress, cancelled):
    """pip installs faster-whisper into a small environment of the app's own (once, ~300 MB):
    nothing to type for the person. The Windows and macOS builds carry it already."""
    if getattr(sys, "frozen", False):
        raise RuntimeError("faster-whisper is missing from this build")
    os.makedirs(DATA_DIR, exist_ok=True)
    vpy = _venv_python()
    if not os.path.exists(vpy):
        progress(_("Installing the transcription (faster-whisper, once, about 300 MB)…"))
        r = subprocess.run([sys.executable, "-m", "venv", "--system-site-packages", VENV_DIR],
                           stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, **_RUN_FLAGS)
        if r.returncode != 0:
            raise RuntimeError(_("The transcription could not be installed: %1", (r.stdout or "")[-300:].strip() or "venv"))
    cmd = [vpy, "-m", "pip", "install", "--upgrade", "--disable-pip-version-check", "--progress-bar", "off", "faster-whisper"]
    proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, errors="replace", **_popen_group_flags())
    tail = []
    for line in proc.stdout:
        if cancelled():
            _kill_proc(proc)
            raise Cancelled()
        line = line.strip()
        if line:
            tail = (tail + [line])[-8:]
            if line.startswith(("Collecting", "Downloading", "Installing")):
                progress(_("Installing the transcription (faster-whisper, once, about 300 MB)…") + "  " + line[:60])
    proc.wait()
    if proc.returncode != 0:
        raise RuntimeError(_("The transcription could not be installed: %1", " ".join(tail)[-300:]))
    if not whisper_available():
        raise RuntimeError(_("The transcription could not be installed: %1", "import"))


# ------------------------------------------------------------------------------------------
# The computer's memory, looked at before a heavy step and while it runs
# ------------------------------------------------------------------------------------------

WHISPER_RAM_GB = {"tiny": 0.5, "base": 0.6, "small": 1.2, "medium": 2.5, "large-v3": 4.0}   # the model once loaded (int8)
TRANSCRIBE_PIECE = 600.0     # seconds heard at a time: Whisper prepares a whole piece at once (3.3 GB an hour, measured)
PIECE_RAM_GB = 0.8           # what one such piece costs
MEMORY_MARGIN_MB = 1024      # what must stay free beside a step's need
MEMORY_FLOOR_MB = 400        # under this while a step runs, it stops (Linux, Windows)
SOUND_RAM_GB = 3.0           # finaliser.py with DeepFilterNet and its measures


class LowMemory(RuntimeError):
    pass


def available_mb():
    """The memory a new task can take without pushing the others out, in MB (0: not known)."""
    try:
        if sys.platform == "darwin":
            out = subprocess.run(["vm_stat"], capture_output=True, text=True, timeout=5).stdout
            page = int((re.search(r"page size of (\d+) bytes", out) or [0, 4096])[1])
            pages = 0
            for name in ("Pages free", "Pages inactive", "Pages speculative", "Pages purgeable"):
                m = re.search(re.escape(name) + r":\s+(\d+)", out)
                pages += int(m.group(1)) if m else 0
            return pages * page // 2 ** 20
        if sys.platform == "win32":
            import ctypes

            class Status(ctypes.Structure):
                _fields_ = [("length", ctypes.c_ulong), ("load", ctypes.c_ulong)] + [(n, ctypes.c_ulonglong) for n in
                            ("total", "avail", "total_page", "avail_page", "total_virtual", "avail_virtual", "avail_extended")]
            st = Status()
            st.length = ctypes.sizeof(Status)
            ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(st))
            return int(st.avail) // 2 ** 20
        for line in open("/proc/meminfo"):
            if line.startswith("MemAvailable:"):
                return int(line.split()[1]) // 1024
    except Exception:
        pass
    return 0


def memory_pressure():
    """macOS's own word on its memory: 1 normal, 2 warning, 4 critical (0 elsewhere or unknown)."""
    if sys.platform != "darwin":
        return 0
    try:
        return int(subprocess.run(["sysctl", "-n", "kern.memorystatus_vm_pressure_level"], capture_output=True, text=True, timeout=5).stdout.strip() or 0)
    except Exception:
        return 0


def memory_short():
    """True when a running step should stop rather than let the computer freeze."""
    if sys.platform == "darwin":
        return memory_pressure() >= 4
    free = available_mb()
    return 0 < free < MEMORY_FLOOR_MB


_memory_looked = [0.0]


def stop_if_memory_short():
    """Called along a long step; looks every two seconds at most."""
    now = time.time()
    if now - _memory_looked[0] < 2.0:
        return
    _memory_looked[0] = now
    if memory_short():
        raise LowMemory(_("Stopped before the computer ran out of memory. Close the apps that use the most memory, or choose a smaller model, then start again."))


def transcription_need_mb(model_size, duration):
    """The model, one piece being prepared, and the sound itself (16 kHz, 4 bytes a sample)."""
    return int((WHISPER_RAM_GB.get(model_size, 2.0) + PIECE_RAM_GB) * 1024 + max(duration, 0) * 16000 * 4 / 2 ** 20)


def ollama_need_mb(url, model):
    """What loading this model asks for (its file and its context), 0 when it is loaded already
    or when Ollama does not say."""
    try:
        loaded = [m.get("name") or m.get("model") for m in ollama_json(url, "/api/ps", timeout=3).get("models", [])]
        if model in loaded or model + ":latest" in loaded:
            return 0
        for m in ollama_json(url, "/api/tags").get("models", []):
            if m.get("name") in (model, model + ":latest"):
                return int(m.get("size", 0) * 1.3) // 2 ** 20
    except Exception:
        pass
    return 0


def piece_bounds(audio, sr, piece=TRANSCRIBE_PIECE, search=20.0):
    """Sample positions that cut a long sound into pieces of about `piece` seconds, each cut at
    the quietest half second found within `search` seconds of the round mark, so that no word is
    split. A sound shorter than a piece and a half stays whole."""
    n, step, bounds = len(audio), int(piece * sr), [0]
    hop = int(0.1 * sr)
    while n - bounds[-1] > step * 1.5:
        target = bounds[-1] + step
        a = target - int(search * sr)
        seg = audio[a:target + int(search * sr)]
        rms = (seg[:len(seg) // hop * hop].reshape(-1, hop) ** 2).mean(axis=1)
        quiet = np.convolve(rms, np.ones(5) / 5, mode="valid")
        bounds.append(a + int(quiet.argmin()) * hop + hop * 5 // 2)
    bounds.append(n)
    return bounds


# Which language is spoken, found before transcribing. Whisper left to itself guesses from the
# first thirty seconds: music, a jingle or a greeting there, and it guesses wrong — and then it
# does not write nonsense, it writes a fluent translation, which nobody notices until reading.
# So the guess is made over several passages spread through the recording, each chosen because
# the voice detector (Silero) hears speech in it, and the probabilities are averaged (the rule of
# Reader's speech module on the phone, Language.kt). The same passages check a language chosen
# by hand: when the recording plainly speaks another one, the app asks before transcribing.
LANG_WINDOW = 30 * 16000     # thirty seconds at 16 kHz: what Whisper looks at for one guess
LANG_PASSAGES = 3            # passages whose guesses are averaged
LANG_CANDIDATES = 9          # places looked at to find them (Silero is quick, Whisper's encoder is not)
LANG_SPEECH = 0.4            # a passage counts as speech above this share
LANG_SURE = 0.7              # for the check: what the detection must be sure of…
LANG_UNLIKELY = 0.1          # …and how little chance it must leave the language chosen


def language_candidates(total, count=LANG_CANDIDATES):
    """Where to look, in samples: `count` windows spread evenly, the first and last kept clear
    of the very edges (jingles live there). A recording shorter than a window is one window."""
    if total <= LANG_WINDOW:
        return [0]
    room = total - LANG_WINDOW
    n = max(1, min(count, max(1, total // LANG_WINDOW)))
    places = []
    for i in range(n):
        p = room * (2 * i + 1) // (2 * n)
        if p not in places:
            places.append(p)
    return places


def choose_passages(shares):
    """From [(place, share of speech or None when Silero could not be had)], the passages to ask
    Whisper about: the most spoken ones. Without the detector, passages spread over the
    recording. None when nothing sounds like speech."""
    if not shares:
        return []
    if any(s is None for _p, s in shares):
        step = max(1.0, len(shares) / LANG_PASSAGES)
        out = []
        for i in range(min(LANG_PASSAGES, len(shares))):
            p = shares[min(int(i * step + step / 2), len(shares) - 1)][0]
            if p not in out:
                out.append(p)
        return out
    ranked = sorted(shares, key=lambda x: -x[1])
    spoken = [p for p, s in ranked if s >= LANG_SPEECH]
    if spoken:
        return sorted(spoken[:LANG_PASSAGES])
    # little speech anywhere: the best place, if there is any speech in it at all
    return [ranked[0][0]] if ranked[0][1] > 0.05 else []


def combine_guesses(guesses):
    """The average of each language's probability over the passages:
    {"language", "confidence", "probs", "passages"}, or None when there were none."""
    usable = [g for g in guesses if g]
    if not usable:
        return None
    total = {}
    for g in usable:
        for k, v in g.items():
            total[k] = total.get(k, 0.0) + v
    probs = {k: v / len(usable) for k, v in total.items()}
    best = max(probs, key=probs.get)
    return {"language": best, "confidence": probs[best], "probs": probs, "passages": len(usable)}


def suggest_language(chosen, heard):
    """Whether the language chosen by hand is plainly not the one spoken: the language to
    suggest instead, or None. Plainly = the detection is sure and gives the chosen one almost no
    chance; an accent, or two languages mixed, must not raise the question."""
    if not heard or not chosen or heard["language"] == chosen:
        return None
    if heard["confidence"] >= LANG_SURE and heard["probs"].get(chosen, 0.0) < LANG_UNLIKELY:
        return heard["language"]
    return None


def _speech_share(window):
    """The share of the window Silero hears as speech; None without the detector (onnxruntime
    is left out of the Windows build)."""
    try:
        from faster_whisper.vad import VadOptions, get_speech_timestamps
        stamps = get_speech_timestamps(window, VadOptions(min_silence_duration_ms=300, speech_pad_ms=0))
    except Exception:
        return None
    return sum(s["end"] - s["start"] for s in stamps) / max(1, len(window))


def _language_probs(model, window):
    """Whisper's probability for each language over one window of thirty seconds."""
    if not getattr(model.model, "is_multilingual", True):
        return {}
    if hasattr(model, "detect_language"):
        _l, _p, probs = model.detect_language(audio=window)
        return {k: float(v) for k, v in probs}
    from faster_whisper.audio import pad_or_trim     # an older faster-whisper: the same, by hand
    features = model.feature_extractor(window)[..., :model.feature_extractor.nb_max_frames]
    result = model.model.detect_language(model.encode(pad_or_trim(features)))[0]
    return {token[2:-2]: float(p) for token, p in result}


def detect_language(model, audio, cancelled=lambda: False):
    """The language heard over a whole recording (float samples at 16 kHz), or None when no
    speech was heard."""
    places = language_candidates(len(audio))
    shares = []
    for at in places:
        if cancelled():
            raise InterruptedError()
        shares.append((at, _speech_share(audio[at:at + LANG_WINDOW])))
    guesses = []
    for at in choose_passages(shares):
        if cancelled():
            raise InterruptedError()
        guesses.append(_language_probs(model, audio[at:at + LANG_WINDOW]))
    return combine_guesses(guesses)


class LanguageDoubt(Exception):
    """The language chosen by hand is plainly not the one heard: asked before transcribing."""

    def __init__(self, heard, suggested):
        super().__init__(suggested)
        self.heard, self.suggested = heard, suggested


def transcribe(wav, language, model_size, duration, progress, cancelled, listening=None, check=True, heard=None):
    """→ (words [[text, start, end, sentence]], language, heard). progress(fraction) along the
    way, listening() when the spoken language is being looked for. With a language chosen and
    `check`, raises LanguageDoubt when the recording plainly speaks another one. `heard` is a
    detection already made for this file (it is not made again)."""
    from faster_whisper import WhisperModel
    os.makedirs(MODELS_DIR, exist_ok=True)
    model = WhisperModel(model_size, device="cpu", compute_type="int8", download_root=MODELS_DIR)
    # the sound is handed over as samples: no PyAV decoding, the same WAV the cuts are measured on
    audio, _sr = read_wav(wav)
    # faster-whisper's voice detection needs onnxruntime, which the Windows build leaves out:
    # without it the whole sound is listened to, rather than nothing transcribed at all
    try:
        import onnxruntime  # noqa: F401
        vad = True
    except Exception:
        vad = False
    # each window is heard on its own (no loop that repeats a sentence over a long stretch), and a
    # stretch of silence of 2 s around a doubtful passage drops what Whisper invented in it
    # heard a piece at a time: Whisper prepares everything it is given at once, and a talk of three
    # hours in one go took 10 GB
    audio = audio.astype(np.float32, copy=False)
    if heard is None and (not language or check):
        if listening:
            listening()
        heard = detect_language(model, audio, cancelled) or {}
    if language and check:
        other = suggest_language(language, heard)
        if other:
            raise LanguageDoubt(heard, other)
    bounds = piece_bounds(audio, _sr)
    # the language heard (or chosen) is told to Whisper for every piece, so that they all agree
    words, k, found = [], -1, language or (heard or {}).get("language") or None
    for a, b in zip(bounds, bounds[1:]):
        if cancelled():
            raise InterruptedError()
        stop_if_memory_short()
        offset = a / _sr
        segments, info = model.transcribe(audio[a:b], language=found, word_timestamps=True,
                                          vad_filter=vad, beam_size=5, condition_on_previous_text=False,
                                          hallucination_silence_threshold=HALLUCINATION_SILENCE)
        for seg in segments:
            k += 1
            if cancelled():
                raise InterruptedError()
            stop_if_memory_short()
            if duration > 0:
                progress(min((offset + seg.end) / duration, 1.0))
            ws = seg.words or []
            if not ws:
                # no timings for this segment: its words spread evenly over it
                parts = words_of(seg.text)
                if parts:
                    step = (seg.end - seg.start) / len(parts)
                    ws = [type("W", (), {"word": p, "start": seg.start + i * step, "end": seg.start + (i + 1) * step})()
                          for i, p in enumerate(parts)]
            for w in ws:
                text = (w.word or "").strip()
                if not text:
                    continue
                glued = words and words[-1][3] == k and (text[0] in "'’-" or words[-1][0][-1] in "'’")
                if glued:
                    words[-1][0] += text
                    words[-1][2] = offset + float(w.end)
                else:
                    words.append([text, offset + float(w.start), offset + float(w.end), k])
        if words:
            found = found or info.language      # the language heard in the first piece that speaks holds for the rest
    return repair_word_timings(words), found or info.language, heard or {}


def repair_word_timings(words):
    """A word that lasts too long (Whisper stretched it over a pause or some music) is brought back
    to a plausible length on the side of its reliable neighbour: traduire.py's
    _repair_aberrant_word_timings, on the words of each segment. A cut placed on such a word
    would otherwise fall seconds away from where it is spoken."""
    by_seg = {}
    for w in words:
        by_seg.setdefault(w[3], []).append(w)
    for ws in by_seg.values():
        if len(ws) < 2:
            continue
        durs = sorted(w[2] - w[1] for w in ws)
        limit = max(WORD_MAX_DUR, WORD_RATIO * durs[len(durs) // 2])
        for i, w in enumerate(ws):
            if w[2] - w[1] <= limit:
                continue
            est = max(0.25, len(w[0]) / WORD_CPS)
            prev_gap = w[1] - ws[i - 1][2] if i > 0 else 999.0
            next_gap = ws[i + 1][1] - w[2] if i + 1 < len(ws) else 999.0
            if next_gap < 2.0:
                w[1] = max(w[2] - est, ws[i - 1][2] if i > 0 else 0.0)
            elif prev_gap < 2.0:
                w[2] = min(w[1] + est, ws[i + 1][1] if i + 1 < len(ws) else w[2])
            else:
                w[2] = w[1] + est
    return words


# ------------------------------------------------------------------------------------------
# Translation and subtitles: the traduction toolkit (traduire.py) does that work, nothing is
# written twice. The app finds it where its own launcher looks (TRADUCTION_DIR, ~/code/traduction,
# ~/code/traduction-toolkit), runs it with the toolkit's Python (TRADUCTION_PYTHON, the conda
# env interview or traduction: the rule of gui.py and monter.py) in a subprocess, and reads
# small JSON lines from it. The translation itself is traduire.py's pipeline: analysis of the
# content (summary, glossary), translation by chunks, proofreading, consistency and glossary
# checks, with a local model (Ollama) or Claude. The subtitles are its re-segmentation
# (two lines of 42 characters, 17 characters a second, the cuts on the speaker's pauses).
# ------------------------------------------------------------------------------------------

TOOLKIT_URL = "https://github.com/funkypitt/traduction-toolkit"
OLLAMA_URL = "http://localhost:11434"
LLM_LOCAL_MODEL = "gemma4:31b"          # traduire.OLLAMA_MODEL (bench 2026-06-22 of the toolkit)
LLM_CLAUDE_MODEL = "claude-opus-5"      # traduire.CLAUDE_MODEL
# The default burn-in style of traduire.py (SUBTITLE_STYLES["default"]) and its rule for a
# picture narrower than 16:9: the lines of 42 characters must still fit.
SUBTITLE_STYLE = ("FontName=Arial,FontSize=24,PrimaryColour=&H00FFFFFF,OutlineColour=&H00000000,"
                  "BorderStyle=1,Outline=2,Shadow=1,MarginV=16")
MAX_LINE = 42                 # traduire.MAX_CHARS_PER_LINE
MAX_CUE = 7.0                 # traduire.MAX_DURATION_SEC
ISO3 = {"fr": "fra", "en": "eng", "de": "deu", "es": "spa", "it": "ita", "pt": "por", "nl": "nld", "ru": "rus",
        "pl": "pol", "ja": "jpn", "zh": "zho"}
PROJECT_EXT = ".rve.json"


def model_label(llm, model=""):
    """Who does the work, named on the patience page: Claude and its model, or Ollama and its."""
    if llm == "claude_code":
        return "Claude Code · " + LLM_CLAUDE_MODEL
    return "Claude " + LLM_CLAUDE_MODEL if llm == "claude" else "Ollama " + (model or LLM_LOCAL_MODEL)


def claude_job(cfg, llm):
    """What a toolkit job needs to reach Claude: the command of Claude Code and its work folder,
    or the key (in the environment); `claude_kind` = which of the two the analysis pass takes."""
    exe = find_claude(quick=True)
    kind = "claude_code" if (llm == "claude_code" or (llm != "claude" and exe and not (cfg.get("anthropic_key") or os.environ.get("ANTHROPIC_API_KEY")))) else "claude"
    return {"claude_exe": exe or "", "work": WORK_DIR, "claude_kind": kind}


SPOKEN_NAMES = {"en": "English", "fr": "French", "de": "German", "es": "Spanish", "it": "Italian", "pt": "Portuguese",
                "nl": "Dutch", "ru": "Russian", "pl": "Polish", "ja": "Japanese", "zh": "Chinese"}


def spoken_name(code):
    """'en' → 'anglais' in a French window: the language as said inside a sentence; '' is the
    language found by listening."""
    if not code:
        return _("recognised automatically")
    return _(SPOKEN_NAMES[code]) if code in SPOKEN_NAMES else lang_label(code)


def lang_label(code):
    """'fr' → 'Français'; a code the app does not list stays as it is; '' is the original text."""
    if not code:
        return _("Original")
    return next((name for c, name in LANGUAGES if c == code), code.upper())


TOOLKIT_DIR_APP = os.path.join(DATA_DIR, "toolkit")        # the copy the app downloads for itself (1.7.0)
TOOLKIT_ZIP = "https://github.com/funkypitt/traduction-toolkit/archive/refs/heads/main.zip"
TOOLKIT_VENV = os.path.join(DATA_DIR, "toolkit-venv")      # the app's own environment for the toolkit's libraries
# The sound: what finaliser.py and nettoyer.py import, named for pip. DeepFilterNet 0.5.6 needs a
# torchaudio that still has torchaudio.backend (removed in 2.9) and does not declare torch itself;
# speechmos's DNSMOS runs on onnxruntime.
TOOLKIT_PACKAGES = {"claude": ["anthropic"],
                    "sound": ["torch==2.8.0", "torchaudio==2.8.0", "deepfilternet", "pyloudnorm", "speechmos", "onnxruntime",
                              "librosa", "soundfile", "scipy"]}
TOOLKIT_IMPORTS = {"deepfilternet": "df.enhance", "torch==2.8.0": "torch", "torchaudio==2.8.0": "torchaudio.backend.common"}  # pip name → module


def toolkit_dir(cfg=None):
    for d in (os.environ.get("TRADUCTION_DIR"), (cfg or {}).get("toolkit_dir"),
              os.path.expanduser("~/code/traduction"), os.path.expanduser("~/code/traduction-toolkit"), TOOLKIT_DIR_APP):
        if d and os.path.isfile(os.path.join(d, "traduire.py")):
            return d
    return None


def _toolkit_venv_python():
    return os.path.join(TOOLKIT_VENV, "Scripts", "python.exe") if sys.platform == "win32" else os.path.join(TOOLKIT_VENV, "bin", "python")


def toolkit_python():
    """The toolkit's interpreter (the rule of gui.py and monter.py): TRADUCTION_PYTHON, the conda
    envs, then the environment the app made for itself, then a system Python. traduire.py itself
    needs only the standard library, anthropic when Claude is asked for."""
    cands = [os.environ.get("TRADUCTION_PYTHON")] + [os.path.expanduser(f"~/miniconda3/envs/{e}/bin/python") for e in ("interview", "traduction")]
    cands.append(_toolkit_venv_python())
    for c in cands:
        if c and os.path.exists(c):
            return c
    return system_python()


# A Python of the app's own for the macOS build (python-build-standalone, the build uv uses):
# /usr/bin/python3 on a Mac is only a stub until the Command Line Tools are installed, and
# calling it opens Apple's install dialog; where they are, it is a Python 3.9 that the sound's
# libraries no longer support. 3.11: the newest Python DeepFilterLib has Apple-silicon wheels for
# (newer ones would need Rust to build it). A release at least two weeks old, checked by its SHA-256.
PYTHON_MAC_URL = ("https://github.com/astral-sh/python-build-standalone/releases/download/20261026/"
                  "cpython-3.11.18+20261026-aarch64-apple-darwin-install_only.tar.gz")
PYTHON_MAC_SHA256 = "cba3455e18516fbe8668cff2820c9b6a53447c552d612443c2b2fb60d390a908"
PYTHON_DIR_APP = os.path.join(DATA_DIR, "python")


def _own_python():
    exe = os.path.join(PYTHON_DIR_APP, "bin", "python3")
    return exe if os.path.isfile(exe) and os.access(exe, os.X_OK) else None


def fetch_python(progress, task):
    """Downloads and unpacks the app's own Python (macOS, 27 MB, once). Returns its interpreter."""
    import hashlib
    import tarfile
    import urllib.request
    os.makedirs(DATA_DIR, exist_ok=True)
    progress(_("Fetching Python for the toolkit (once, 27 MB)…"))
    tpath = os.path.join(DATA_DIR, "python.tar.gz")
    digest = hashlib.sha256()
    req = urllib.request.Request(PYTHON_MAC_URL, headers={"User-Agent": APP + "/" + VERSION})
    with https_open(req, timeout=300) as r, open(tpath, "wb") as f:
        while True:
            if task.get("cancelled"):
                raise Cancelled()
            chunk = r.read(1 << 16)
            if not chunk:
                break
            digest.update(chunk)
            f.write(chunk)
    if digest.hexdigest() != PYTHON_MAC_SHA256:
        os.unlink(tpath)
        raise RuntimeError(_("%1 could not be fetched.", "Python") + " (SHA-256)")
    fresh = PYTHON_DIR_APP + ".new"
    shutil.rmtree(fresh, ignore_errors=True)
    os.makedirs(fresh)
    with tarfile.open(tpath) as tar:
        for m in tar.getmembers():
            if m.name.startswith("/") or ".." in m.name.split("/"):
                raise RuntimeError("archive")
        tar.extractall(fresh)
    src = os.path.join(fresh, "python")
    if not os.path.isfile(os.path.join(src, "bin", "python3")):
        shutil.rmtree(fresh, ignore_errors=True)
        raise RuntimeError(_("%1 could not be fetched.", "Python"))
    shutil.rmtree(PYTHON_DIR_APP, ignore_errors=True)
    shutil.move(src, PYTHON_DIR_APP)
    shutil.rmtree(fresh, ignore_errors=True)
    os.unlink(tpath)
    exe = _own_python()
    r = subprocess.run([exe, "-c", "import ssl, venv"], capture_output=True, text=True, timeout=120)
    if r.returncode != 0:
        raise RuntimeError(_("%1 could not be fetched.", "Python") + ": " + (r.stderr or "")[-200:])
    return exe


def system_python():
    """A Python outside the bundle, to make environments with: the one running the app, or the
    system's (py or python on Windows, skipping Microsoft Store's WindowsApps stub). The macOS
    build uses only its own (fetch_python), never /usr/bin/python3; None until fetched."""
    if not getattr(sys, "frozen", False):
        return sys.executable
    if sys.platform == "darwin":
        return _own_python()
    for name in (("py", "python", "python3") if sys.platform == "win32" else ("python3", "python")):
        found = shutil.which(name)
        if not found:
            continue
        if sys.platform == "win32" and "windowsapps" in found.lower():
            continue
        try:
            r = subprocess.run([found, "-c", "import sys; print(sys.version_info[0])"],
                               capture_output=True, text=True, timeout=10, **_RUN_FLAGS)
            if r.returncode == 0 and r.stdout.strip() == "3":
                return found
        except (OSError, subprocess.TimeoutExpired):
            continue
    return None


def python_has(py, packages):
    """Whether `py` imports the modules of these pip packages."""
    mods = [TOOLKIT_IMPORTS.get(p, p) for p in packages]
    if not mods:
        return True
    if not py:  # no Python for the toolkit yet (the macOS app fetches its own at the first need)
        return False
    try:
        r = subprocess.run([py, "-c", "import " + ", ".join(mods)], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                           timeout=180, **_RUN_FLAGS)
        return r.returncode == 0
    except (OSError, subprocess.TimeoutExpired):
        return False


def install_toolkit(progress, task):
    """Downloads the toolkit (the GitHub zip of its main branch, a few MB) into the app's data
    folder, without git; a copy already there is replaced. Returns its folder."""
    import urllib.request
    import zipfile
    os.makedirs(DATA_DIR, exist_ok=True)
    zpath = os.path.join(DATA_DIR, "toolkit.zip")
    progress(_("Downloading the traduction toolkit…"))
    req = urllib.request.Request(TOOLKIT_ZIP, headers={"User-Agent": APP + "/" + VERSION})
    with https_open(req, timeout=120) as r, open(zpath, "wb") as f:
        while True:
            if task.get("cancelled"):
                raise Cancelled()
            chunk = r.read(1 << 16)
            if not chunk:
                break
            f.write(chunk)
    fresh = TOOLKIT_DIR_APP + ".new"
    shutil.rmtree(fresh, ignore_errors=True)
    with zipfile.ZipFile(zpath) as z:
        names = z.namelist()
        if any(n.startswith("/") or ".." in n.split("/") for n in names):
            raise RuntimeError("archive")
        z.extractall(fresh)
        top = names[0].split("/")[0] if names else ""
    src = os.path.join(fresh, top) if top and os.path.isdir(os.path.join(fresh, top)) else fresh
    if not os.path.isfile(os.path.join(src, "traduire.py")):
        shutil.rmtree(fresh, ignore_errors=True)
        raise RuntimeError(_("The archive does not hold traduire.py."))
    shutil.rmtree(TOOLKIT_DIR_APP, ignore_errors=True)
    shutil.move(src, TOOLKIT_DIR_APP)
    shutil.rmtree(fresh, ignore_errors=True)
    os.unlink(zpath)
    return TOOLKIT_DIR_APP


def prepare_toolkit_python(packages, progress, task):
    """The Python that will run the toolkit, with `packages` importable: the one toolkit_python()
    names when it has them; otherwise the app's own environment, made once with the system
    Python and completed by pip (anthropic for Claude; deepfilternet, pyloudnorm and speechmos
    for the sound, which bring torch: about half a gigabyte, once). The person's own
    environments are never touched. pip's lines go to `progress`."""
    py = toolkit_python()
    if py and python_has(py, packages):
        return py
    vpy = _toolkit_venv_python()
    if os.path.exists(vpy) and getattr(sys, "frozen", False) and sys.platform == "darwin":
        # an environment made by an earlier version from /usr/bin/python3 (3.9): made again on the app's own Python
        cfg_text = ""
        try:
            cfg_text = Path(TOOLKIT_VENV, "pyvenv.cfg").read_text(encoding="utf-8", errors="replace")
        except OSError:
            pass
        if PYTHON_DIR_APP not in cfg_text:
            shutil.rmtree(TOOLKIT_VENV, ignore_errors=True)
    if not os.path.exists(vpy):
        base = system_python()
        if not base and getattr(sys, "frozen", False) and sys.platform == "darwin":
            base = fetch_python(progress, task)
        if not base:
            raise RuntimeError(_("No Python was found to set the toolkit up with."))
        progress(_("Preparing the toolkit's environment (once)…"))
        r = subprocess.run([base, "-m", "venv", TOOLKIT_VENV], stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, **_RUN_FLAGS)
        if r.returncode != 0 or not os.path.exists(vpy):
            raise RuntimeError(_("The toolkit's environment could not be made: %1", (r.stdout or "")[-300:].strip() or "venv"))
    if python_has(vpy, packages):
        return vpy
    what = ", ".join(re.split(r"[=<>]", p)[0] for p in packages)
    progress(_("Installing %1 (once)…", what))
    steps = [packages]
    # On CPU-only Linux (no NVIDIA and no AMD ROCm), fetch the small CPU torch wheels instead of 2.5 GB of CUDA libraries
    if (sys.platform.startswith("linux") and "torch==2.8.0" in packages
            and not shutil.which("nvidia-smi") and not os.path.exists("/dev/kfd")):
        torch_pkgs = [p for p in packages if p.startswith(("torch==", "torchaudio=="))]
        rest_pkgs = [p for p in packages if p not in torch_pkgs]
        steps = [ ["--index-url", "https://download.pytorch.org/whl/cpu"] + torch_pkgs ] + ([rest_pkgs] if rest_pkgs else [])
    tail = []
    for pkg_args in steps:
        cmd = [vpy, "-m", "pip", "install", "--upgrade", "--disable-pip-version-check", "--progress-bar", "off"] + pkg_args
        proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, errors="replace", **_popen_group_flags())
        task["proc"] = proc
        try:
            for line in proc.stdout:
                if task.get("cancelled"):
                    _kill_proc(proc)
                    raise Cancelled()
                line = line.strip()
                if line:
                    tail = (tail + [line])[-8:]
                    if line.startswith(("Collecting", "Downloading", "Installing")):
                        progress(_("Installing %1 (once)…", what) + "  " + line[:60])
            proc.wait()
        finally:
            task["proc"] = None
        if proc.returncode != 0:
            raise RuntimeError(_("%1 could not be installed: %2", what, " ".join(tail)[-300:] or "pip"))
    if not python_has(vpy, packages):
        raise RuntimeError(_("%1 could not be installed: %2", what, " ".join(tail)[-300:] or "import"))
    return vpy


def claude_env(cfg):
    """The Anthropic key the app keeps in its settings (1.7.0), for the toolkit's subprocess;
    the environment's own key otherwise."""
    key = (cfg or {}).get("anthropic_key") or ""
    return {"ANTHROPIC_API_KEY": key} if key else {}


# ------------------------------------------------------------------------------------------
# Getting started (1.8.0): what this computer has, and the buttons that put the rest in place.
# Claude Code = the `claude` command on the person's own plan (no key), the way Reader's Writer
# uses it; Ollama = a model on this computer; or an Anthropic key.
# ------------------------------------------------------------------------------------------

STRIP_ENV = ("ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN", "CLAUDE_CODE_OAUTH_TOKEN", "ANTHROPIC_BASE_URL")
CLAUDE_INSTALL = "curl -fsSL https://claude.ai/install.sh | bash"
WORK_DIR = os.path.join(DATA_DIR, "work")
OLLAMA_DOWNLOAD = "https://ollama.com/download"
OLLAMA_INSTALL_LINUX = "curl -fsSL https://ollama.com/install.sh | sh"
# The local models of the toolkit's family, by what the computer can carry: (model, memory needed in GB, download in GB)
MAC_RESERVE_GB = 8      # of a Mac's one memory, left to macOS and the open apps
MODEL_LADDER = [("gemma4:31b", 40, 20), ("gemma4:26b-a4b", 28, 18), ("gemma4:12b", 14, 8), ("gemma4:e4b", 9, 7)]
WHISPER_SIZES = {"tiny": "75 MB", "base": "145 MB", "small": "460 MB", "medium": "1.5 GB", "large-v3": "3 GB"}
# What each choice costs and gives, said on the getting-started page (measured on a laptop's processor)
WHISPER_NOTES = {"tiny": "the fastest, rough words and timings: good to try the app, not to publish",
                 "base": "fast, still rough; acceptable for English only",
                 "small": "the default: good words in most languages, about as long as the recording lasts",
                 "medium": "better words and names, about three times slower, 1.5 GB",
                 "large-v3": "the best words, about ten times slower on a processor, 3 GB on disk and 4 GB of memory"}
LOCAL_NOTES = {"gemma4:e4b": "small and fast; translations to be reread", "gemma4:12b": "decent translations, a few minutes for a talk",
               "gemma4:26b-a4b": "good translations, fast on a Mac with 32 GB", "gemma4:31b": "the toolkit's best local model; slow without a big graphics card"}


def size_text(text):
    """« 460 MB » as the language writes it: Mo and Go in French."""
    return text.replace(" MB", " Mo").replace(" GB", " Go") if _LANG == "fr" else text


def claude_places():
    """Where Claude Code's installers put the command: the native installer, npm (global,
    Homebrew, nvm, volta), the distribution."""
    home = os.path.expanduser("~")
    if sys.platform == "win32":
        appdata = os.environ.get("APPDATA") or os.path.join(home, "AppData", "Roaming")
        localapp = os.environ.get("LOCALAPPDATA") or os.path.join(home, "AppData", "Local")
        roots = [
            os.path.join(home, ".local", "bin"),
            os.path.join(home, ".claude", "local"),
            os.path.join(localapp, "Programs", "claude"),
            os.path.join(localapp, "AnthropicClaude"),
            os.path.join(appdata, "npm"),
            os.path.join(home, ".volta", "bin"),
        ]
        return [os.path.join(r, n) for r in roots for n in ("claude.exe", "claude.cmd", "claude.bat")]
    places = [os.path.join(home, ".local", "bin", "claude"), os.path.join(home, ".claude", "local", "claude"),
              os.path.join(home, ".npm-global", "bin", "claude"), os.path.join(home, ".volta", "bin", "claude"),
              "/opt/homebrew/bin/claude", "/usr/local/bin/claude", "/usr/bin/claude"]
    places += sorted(glob.glob(os.path.join(home, ".nvm", "versions", "node", "*", "bin", "claude")), reverse=True)
    return places


def login_shell_which(name):
    """The command as the login shell sees it: an app opened from the Finder or a launcher
    inherits none of the PATH set in .zshrc or .profile."""
    try:
        shell = os.environ.get("SHELL") or "/bin/sh"
        out = subprocess.run([shell, "-l", "-c", "command -v " + name], capture_output=True, text=True, timeout=10).stdout.strip().splitlines()
        if out and os.path.isfile(out[-1]) and os.access(out[-1], os.X_OK):
            return out[-1]
    except Exception:
        pass
    return None


def find_claude(quick=False):
    """The claude command; quick = without the login shell (10 s at worst)."""
    for c in claude_places():
        if os.path.isfile(c) and os.access(c, os.X_OK):
            return c
    return shutil.which("claude") or (None if quick or sys.platform == "win32" else login_shell_which("claude"))


def claude_child_env():
    """The environment for `claude`: no API key or token (the plan is what pays), the usual
    places on the PATH, a HOME."""
    env = dict(os.environ)
    for k in STRIP_ENV:
        env.pop(k, None)
    extra = [os.path.dirname(c) for c in claude_places()] + ["/usr/local/bin", "/usr/bin", "/bin"]
    env["PATH"] = os.pathsep.join(extra + [d for d in env.get("PATH", "").split(os.pathsep) if d and d not in extra])
    env.setdefault("HOME", os.path.expanduser("~"))
    return env


def claude_test(exe):
    """One short answer through `claude -p`. Returns (ok, message)."""
    os.makedirs(WORK_DIR, exist_ok=True)
    cmd = [exe, "-p", "--output-format", "json", "--setting-sources", "", "--strict-mcp-config", "--tools", "",
           "--model", "sonnet", "Answer with the single word OK."]
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=180, env=claude_child_env(), cwd=WORK_DIR, **_RUN_FLAGS)
    except subprocess.TimeoutExpired:
        return False, _("Claude Code did not answer in time.")
    except OSError as ex:
        return False, str(ex)
    out = (r.stdout or "").strip()
    low = (out + " " + (r.stderr or "")).lower()
    if "not logged in" in low or "/login" in low or "authentication" in low or "oauth" in low:
        return False, _("Claude Code is installed but not signed in: click « Sign in ».")
    try:
        data = json.loads(out)
        if data.get("is_error"):
            return False, str(data.get("result", ""))[:200]
        return "ok" in str(data.get("result", "")).lower(), str(data.get("result", ""))[:80]
    except ValueError:
        return False, (r.stderr or out or "claude")[-200:]


def claude_signed_in(exe):
    """True or False from `claude auth status` (a quick look, nothing sent to the model); None
    when this Claude Code cannot say (one older than its `auth` command)."""
    try:
        r = subprocess.run([exe, "auth", "status", "--json"], capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=20,
                           env=claude_child_env(), **_RUN_FLAGS)
        data = json.loads(r.stdout or "")
        return bool(data.get("loggedIn")) if isinstance(data, dict) and "loggedIn" in data else None
    except (OSError, subprocess.TimeoutExpired, ValueError):
        return None


def claude_sign_in(exe, progress, task, wait=900):
    """The sign-in of Claude Code without a terminal: `claude auth login` opens the browser on
    claude.ai and waits there for the account to say yes. Returns `exe` once signed in."""
    proc = subprocess.Popen([exe, "auth", "login", "--claudeai"], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                            stderr=subprocess.STDOUT, text=True, errors="replace", env=claude_child_env(), **_popen_group_flags())
    task["proc"] = proc

    waiting = _("Your browser opened on claude.ai: sign in to your Claude account and click « Authorize ». The app waits here, then goes on by itself.")

    def read():   # its address, for a browser that did not open
        for line in proc.stdout:
            m = re.search(r"https://\S+", line)
            if m:
                progress(waiting + " " + _("If the browser did not open, copy this address into it: %1", m.group(0)))
    threading.Thread(target=read, daemon=True).start()
    progress(waiting)
    t0 = time.time()
    try:
        while time.time() - t0 < wait:
            if task.get("cancelled"):
                raise Cancelled()
            time.sleep(2)
            if claude_signed_in(exe):
                return exe
            if proc.poll() is not None:
                time.sleep(1)
                if claude_signed_in(exe):
                    return exe
                raise RuntimeError(_("The sign-in did not finish. Try again, or use « Sign in with the Terminal »."))
        raise RuntimeError(_("The browser did not answer within 15 minutes. Try again."))
    finally:
        if proc.poll() is None:
            _kill_proc(proc)
        task["proc"] = None


def install_claude(progress, task):
    """The native installer of Claude Code, as its site says. Returns the command found after."""
    if sys.platform == "win32":
        cmd = ["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-Command", "irm https://claude.ai/install.ps1 | iex"]
    else:
        cmd = ["bash", "-lc", CLAUDE_INSTALL]
    proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, errors="replace",
                            env=claude_child_env(), **_popen_group_flags())
    task["proc"] = proc
    tail = []
    try:
        for line in proc.stdout:
            if task.get("cancelled"):
                _kill_proc(proc)
                raise Cancelled()
            line = line.strip()
            if line:
                tail = (tail + [line])[-6:]
                progress(_("Installing Claude Code…") + "  " + line[:70])
        proc.wait()
    finally:
        task["proc"] = None
    found = find_claude()
    if (proc.returncode != 0 or not found) and sys.platform == "win32" and shutil.which("npm"):
        proc2 = subprocess.Popen(["cmd.exe", "/c", "npm", "install", "-g", "@anthropic-ai/claude-code"],
                                 stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, errors="replace",
                                 env=claude_child_env(), **_popen_group_flags())
        task["proc"] = proc2
        try:
            for line in proc2.stdout:
                if task.get("cancelled"):
                    _kill_proc(proc2)
                    raise Cancelled()
                if line.strip():
                    tail = (tail + [line.strip()])[-6:]
            proc2.wait()
        finally:
            task["proc"] = None
        found = find_claude()
    if not found:
        raise RuntimeError(" ".join(tail)[-300:] or ("install.ps1" if sys.platform == "win32" else "install.sh"))
    return found


def open_terminal(command):
    """Opens the person's terminal on `command` (the sign-in of Claude Code is interactive).
    Returns False when no terminal was found."""
    if sys.platform == "win32":
        try:
            wt = shutil.which("wt")
            if wt:
                subprocess.Popen([wt, "cmd.exe", "/k", f'"{command}"'])
            else:
                subprocess.Popen(["cmd.exe", "/c", "start", "", "cmd.exe", "/k", f'"{command}"'])
            return True
        except OSError:
            return False
    if sys.platform == "darwin":
        # a .command file opened by Terminal: no Apple Events (the build may not ask macOS for them)
        import shlex
        os.makedirs(WORK_DIR, exist_ok=True)
        path = os.path.join(WORK_DIR, "sign-in.command")
        with open(path, "w", encoding="utf-8") as f:
            f.write("#!/bin/zsh -l\ncd ~\n" + shlex.quote(command) + "\n")
        os.chmod(path, 0o755)
        return subprocess.run(["open", "-a", "Terminal", path], capture_output=True).returncode == 0
    for term, args in (("x-terminal-emulator", ["-e"]), ("cosmic-term", ["--"]), ("gnome-terminal", ["--"]), ("konsole", ["-e"]),
                       ("xfce4-terminal", ["-x"]), ("kitty", []), ("alacritty", ["-e"]), ("xterm", ["-e"])):
        exe = shutil.which(term)
        if exe:
            try:
                subprocess.Popen([exe] + args + ["bash", "-lc", command + "; exec bash"], start_new_session=True)
                return True
            except OSError:
                continue
    return False


def _ollama_places():
    if sys.platform == "win32":
        localapp = os.environ.get("LOCALAPPDATA") or os.path.expanduser(r"~\AppData\Local")
        prog = os.environ.get("ProgramFiles") or r"C:\Program Files"
        return [os.path.join(localapp, "Programs", "Ollama", "ollama.exe"), os.path.join(prog, "Ollama", "ollama.exe")]
    return ["/usr/local/bin/ollama", "/opt/homebrew/bin/ollama", "/usr/bin/ollama",
            "/Applications/Ollama.app/Contents/Resources/ollama",
            os.path.expanduser("~/Applications/Ollama.app/Contents/Resources/ollama")]


def ollama_installed_quick():
    """Ollama in one of its usual places, without asking the login shell."""
    return any(os.path.isfile(c) for c in _ollama_places()) or bool(shutil.which("ollama"))


def find_ollama():
    for c in _ollama_places():
        if os.path.isfile(c) and os.access(c, os.X_OK):
            return c
    return shutil.which("ollama") or (None if sys.platform == "win32" else login_shell_which("ollama"))


def ollama_json(url, path, timeout=5, data=None):
    import urllib.request
    req = urllib.request.Request(url.rstrip("/") + path, data=json.dumps(data).encode() if data is not None else None,
                                 headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read().decode("utf-8", "replace") or "{}")


def ollama_models(url):
    try:
        return [m["name"] for m in ollama_json(url, "/api/tags").get("models", [])]
    except Exception:
        return []


def ollama_start(exe):
    """Starts Ollama: the Mac app when it is there, else `ollama serve` detached. Waits up to 10 s."""
    try:
        if sys.platform == "darwin" and (os.path.isdir("/Applications/Ollama.app") or os.path.isdir(os.path.expanduser("~/Applications/Ollama.app"))):
            subprocess.Popen(["open", "-a", "Ollama"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        else:
            subprocess.Popen([exe, "serve"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True, **_RUN_FLAGS)
    except OSError:
        return False
    for _k in range(60):      # the Mac app takes longer the first time
        time.sleep(0.5)
        if ollama_answers(OLLAMA_URL):
            return True
    return False


def ram_mb():
    try:
        if sys.platform == "darwin":
            return int(subprocess.run(["sysctl", "-n", "hw.memsize"], capture_output=True, text=True, timeout=5).stdout.strip() or 0) // 2 ** 20
        if sys.platform == "win32":
            import ctypes

            class Status(ctypes.Structure):
                _fields_ = [("length", ctypes.c_ulong), ("load", ctypes.c_ulong)] + [(n, ctypes.c_ulonglong) for n in
                            ("total", "avail", "total_page", "avail_page", "total_virtual", "avail_virtual", "avail_extended")]
            st = Status()
            st.length = ctypes.sizeof(Status)
            ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(st))
            return int(st.total) // 2 ** 20
        with open("/proc/meminfo") as f:
            for line in f:
                if line.startswith("MemTotal:"):
                    return int(line.split()[1]) // 1024
    except Exception:
        pass
    return 0


def vram_mb():
    try:
        out = subprocess.run(["nvidia-smi", "--query-gpu=memory.total", "--format=csv,noheader,nounits"],
                             capture_output=True, text=True, timeout=10, **_RUN_FLAGS)
        if out.returncode == 0 and out.stdout.strip():
            return int(out.stdout.strip().splitlines()[0])
    except Exception:
        pass
    if sys.platform.startswith("linux"):
        best = 0
        for p in glob.glob("/sys/class/drm/card*/device/mem_info_vram_total"):
            try:
                best = max(best, int(Path(p).read_text().strip()) // 2 ** 20)
            except (OSError, ValueError):
                pass
        if best:
            return best
    return 0


def recommended_model(ram, vram=0):
    """(model, download GB) this computer can carry, or None: a graphics card's memory, or the
    unified memory of a Mac less what the system and the open apps need (a model loaded by
    Metal cannot be swapped out: a Mac that runs short freezes whole), or the RAM (slower)."""
    room = max(vram, ram - MAC_RESERVE_GB * 1024 if sys.platform == "darwin" else ram * 0.7) / 1024
    for model, need, size in MODEL_LADDER:
        if room >= need:
            return model, size
    return None


def ollama_pull(url, model, progress, task):
    """Downloads a model through Ollama's API, the percentage on the way."""
    import urllib.request
    req = urllib.request.Request(url.rstrip("/") + "/api/pull", data=json.dumps({"name": model, "stream": True}).encode(),
                                 headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=60) as r:
        for raw in r:
            if task.get("cancelled"):
                raise Cancelled()
            try:
                msg = json.loads(raw.decode("utf-8", "replace"))
            except ValueError:
                continue
            if msg.get("error"):
                raise RuntimeError(msg["error"])
            total, done = msg.get("total") or 0, msg.get("completed") or 0
            if total:
                progress(_("Downloading %1… %2 %", model, int(100 * done / total)))
            else:
                progress(_("Downloading %1…", model) + "  " + str(msg.get("status", ""))[:50])
    if model not in ollama_models(url) and model + ":latest" not in ollama_models(url):
        raise RuntimeError(_("the model is not there after the download"))


def ollama_test(url, model):
    """One word from the model, which is unloaded right after (keep_alive 0): Ollama would keep
    it in memory for five minutes, beside whatever is started next. Returns (ok, message)."""
    try:
        data = ollama_json(url, "/api/generate", timeout=300, data={"model": model, "prompt": "Answer with the single word OK.", "stream": False, "think": False, "keep_alive": 0})
        text = str(data.get("response", "")).strip()
        return bool(text), text[:80]
    except Exception as ex:
        return False, str(ex)[:200]


def anthropic_key_test(key):
    """One tiny request to the API. Returns (ok, message)."""
    import urllib.request
    import urllib.error
    body = {"model": LLM_CLAUDE_MODEL, "max_tokens": 8, "messages": [{"role": "user", "content": "Answer with the single word OK."}]}
    req = urllib.request.Request("https://api.anthropic.com/v1/messages", data=json.dumps(body).encode(),
                                 headers={"Content-Type": "application/json", "x-api-key": key, "anthropic-version": "2023-06-01"})
    try:
        with https_open(req, timeout=60) as r:
            data = json.loads(r.read().decode("utf-8", "replace"))
        return True, "".join(b.get("text", "") for b in data.get("content", []))[:80]
    except urllib.error.HTTPError as ex:
        if ex.code in (401, 403):
            return False, _("The key is refused by Anthropic.")
        return False, f"HTTP {ex.code}"
    except Exception as ex:
        return False, str(ex)[:200]


def whisper_model_present(size):
    """faster-whisper's model files, as it stores them under the data folder."""
    for d in glob.glob(os.path.join(MODELS_DIR, f"models--*--faster-whisper-{size}", "snapshots", "*")):
        if os.path.isfile(os.path.join(d, "model.bin")):
            return True
    return False


def _size_bytes(label):
    """'3 GB' or '460 MB' (WHISPER_SIZES) in bytes, 0 if unknown."""
    m = re.match(r"([\d.]+)\s*([MG])B", label or "")
    return int(float(m.group(1)) * (1e9 if m.group(2) == "G" else 1e6)) if m else 0


def download_whisper_model(size, task=None, say=None):
    """The model's files only (not loaded: large-v3 would take 3 GB of memory for nothing), in a
    thread of its own while this one tells how far it is and stops waiting when Stop is pressed
    (the part already there is kept, the next try goes on from it)."""
    from faster_whisper.utils import download_model
    import threading
    os.makedirs(MODELS_DIR, exist_ok=True)
    outcome = {}

    def fetch():
        try:
            download_model(size, cache_dir=MODELS_DIR)
        except BaseException as ex:  # noqa: BLE001 - told by the waiting thread
            outcome["error"] = ex
        outcome["done"] = True
    blobs = glob.glob(os.path.join(MODELS_DIR, f"models--*--faster-whisper-{size}", "blobs"))
    for d in blobs:  # parts left by downloads given up long ago (each try starts a file of its own)
        for f in glob.glob(os.path.join(d, "*.incomplete")):
            try:
                if time.time() - os.path.getmtime(f) > 3600:
                    os.remove(f)
            except OSError:
                pass
    started, speed = time.time(), []
    threading.Thread(target=fetch, daemon=True).start()
    total = _size_bytes(WHISPER_SIZES.get(size, ""))
    while not outcome.get("done"):
        time.sleep(0.5)
        if task is not None and task.get("cancelled"):
            raise RuntimeError(_("Cancelled."))
        if say:
            blobs = blobs or glob.glob(os.path.join(MODELS_DIR, f"models--*--faster-whisper-{size}", "blobs"))
            got = 0
            for d in blobs:
                for f in os.listdir(d):
                    try:
                        path = os.path.join(d, f)
                        if not f.endswith(".incomplete") or os.path.getmtime(path) >= started - 5:
                            got += os.path.getsize(path)
                    except OSError:
                        pass
            if total:
                now = time.time()
                speed.append((now, got))
                while len(speed) > 2 and now - speed[0][0] > 10:   # the speed of the last ten seconds
                    speed.pop(0)
                (t0, g0), rate = speed[0], 0.0
                if now - t0 > 1:
                    rate = (got - g0) / (now - t0)
                pace = ""
                if rate > 0:
                    left = max(0, total - got) / rate
                    pace = f" · {rate / 1e6:.1f} MB/s · " + _("about %1 left", f"{int(left // 60)} min" if left >= 90 else f"{int(left)} s")
                say(_("Downloading the model « %1 »: %2 of about %3 (%4 %).", size, f"{got / 1e9:.2f} GB" if total >= 1e9 else f"{got / 1e6:.0f} MB",
                      WHISPER_SIZES.get(size, ""), str(min(99, int(got * 100 / total)))).rstrip(".") + pace)
    if "error" in outcome:
        raise outcome["error"]
    return whisper_model_present(size)


def probe_setup(cfg, say=None):
    """What the getting-started page shows: one dict, measured in the background. `say(key)` is
    told which step is being checked (edit, transcribe, toolkit, model, sound)."""
    say = say or (lambda key: None)
    say("edit")
    ff = ffmpeg_exe()
    say("transcribe")
    size = cfg.get("model", MODEL_DEFAULT)
    whisper, whisper_model = whisper_available(), whisper_model_present(size)
    say("toolkit")
    tk = toolkit_dir(cfg)
    say("model")
    claude, ollama_bin, up = find_claude(quick=True), find_ollama(), ollama_answers(OLLAMA_URL)
    ram, vram = ram_mb(), vram_mb()
    models = ollama_models(OLLAMA_URL) if up else []
    say("sound")
    return {"ffmpeg": ff, "whisper": whisper, "size": size, "whisper_model": whisper_model,
            "toolkit": tk, "claude": claude, "claude_auth": claude_signed_in(claude) if claude else None,
            "ollama_bin": ollama_bin, "ollama_up": up,
            "ollama_models": models, "ram": ram, "vram": vram, "recommended": recommended_model(ram, vram),
            "sound_ready": bool(tk) and python_has(toolkit_python(), TOOLKIT_PACKAGES["sound"]),
            "ffmpeg_named": bool(_own_tool("ffmpeg") and _own_tool("ffprobe") and _own_tool("ffmpeg-static")) if sys.platform == "darwin"
            else bool(shutil.which("ffmpeg") and shutil.which("ffprobe")) or bool(_own_tool("ffmpeg") and _own_tool("ffprobe"))}


# What runs in the toolkit's Python: traduire.py's passes, in the order of its main(). Its own
# messages go to stderr, the app reads them for its gauge; the answers come as "@@ {json}".
TOOLKIT_BRIDGE = r"""
import json, os, sys, time, traceback
from dataclasses import asdict
job = json.load(open(sys.argv[1], encoding="utf-8"))
sys.path.insert(0, job["toolkit"])
channel = sys.stdout
sys.stdout = sys.stderr


def say(**kw):
    channel.write("@@ " + json.dumps(kw, ensure_ascii=False) + "\n")
    channel.flush()


try:
    import traduire as t
    segments = [t.Segment(d["index"], d["start"], d["end"], d["text"], d.get("text_tgt", ""),
                          words=d.get("words", []), lang=d.get("lang", "")) for d in job["segments"]]

    class _ClaudeCodeClient:
        # client.messages.create through `claude -p` on the person's own plan (no key). A forced
        # tool_use becomes an answer in JSON, parsed here into a tool_use block; thinking never shows.
        def __init__(self, exe, model, work):
            self.exe, self.model, self.work = exe, model, work
            self.messages = self

        @staticmethod
        def _flat(content):
            if isinstance(content, list):
                return "\n".join(str(b.get("text", "")) for b in content if isinstance(b, dict))
            return str(content or "")

        def create(self, **kw):
            import re as _re
            import subprocess as _sp
            from types import SimpleNamespace as NS
            system = self._flat(kw.get("system"))
            prompt = "\n\n".join(self._flat(m.get("content")) for m in kw.get("messages", []))
            tool = None
            choice = kw.get("tool_choice") or {}
            if kw.get("tools") and choice.get("type") == "tool":
                tool = next((x for x in kw["tools"] if x.get("name") == choice.get("name")), None)
            if tool:
                prompt += ("\n\n=== FORMAT DE RÉPONSE OBLIGATOIRE ===\nRéponds UNIQUEMENT par un objet JSON, sans texte autour et sans "
                           "balises ```, conforme à ce schéma JSON :\n" + json.dumps(tool.get("input_schema", {}), ensure_ascii=False)
                           + "\nRôle de cet objet : " + str(tool.get("description", "")))
            cmd = [self.exe, "-p", "--output-format", "json", "--setting-sources", "", "--strict-mcp-config", "--tools", ""]
            if self.model:
                cmd += ["--model", self.model]
            if system:
                cmd += ["--system-prompt", system]
            env = dict(os.environ)
            for k in ("ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN", "CLAUDE_CODE_OAUTH_TOKEN", "ANTHROPIC_BASE_URL"):
                env.pop(k, None)
            os.makedirs(self.work, exist_ok=True)
            # traduire.py retries only the errors of the anthropic library: an overloaded plan, a
            # timeout or an answer that is not JSON are retried here, three tries in all
            delays = [15, 45]
            while True:
                try:
                    return self._once(cmd, prompt, env, tool, _re, _sp, NS)
                except Exception as ex:
                    said = str(ex).lower()
                    if any(k in said for k in ("login", "log in", "authenticat", "credit")):
                        raise
                    if not delays:
                        if tool and isinstance(ex, ValueError):
                            # still no JSON: an empty answer, and traduire.py asks again for the missing lines
                            return NS(content=[NS(type="tool_use", name=tool["name"], input={})], stop_reason="tool_use")
                        raise
                    print(f"claude: {type(ex).__name__}: {str(ex)[:200]} — another try in {delays[0]} s", flush=True)
                    time.sleep(delays.pop(0))

        def _once(self, cmd, prompt, env, tool, _re, _sp, NS):
            flags = {"creationflags": 0x08000000} if sys.platform == "win32" else {}
            r = _sp.run(cmd, input=prompt, capture_output=True, text=True, encoding="utf-8", errors="replace", env=env, cwd=self.work, timeout=1800, **flags)
            if r.returncode != 0:
                raise RuntimeError("claude: " + (r.stderr or r.stdout or "")[-300:].strip())
            data = json.loads(r.stdout)
            text = str(data.get("result", ""))
            if data.get("is_error"):
                raise RuntimeError("claude: " + text[:300])
            if tool:
                body = _re.sub(r"^```[a-zA-Z]*\s*|\s*```$", "", text.strip())
                dec = json.JSONDecoder()
                obj = None
                pos = body.find("{")
                while pos >= 0:
                    try:
                        cand, _end = dec.raw_decode(body[pos:])
                        if isinstance(cand, dict):
                            obj = cand
                            break
                    except ValueError:
                        pass
                    pos = body.find("{", pos + 1)
                if obj is None:
                    raise ValueError("no JSON object in the answer")
                return NS(content=[NS(type="tool_use", name=tool["name"], input=obj)], stop_reason="tool_use")
            return NS(content=[NS(type="text", text=text)], stop_reason="end_turn")

    def make_client(job):
        if job.get("llm") == "claude_code":
            import types
            if "anthropic" not in sys.modules:
                # traduire.py's retry wrapper imports anthropic on an error: a stand-in with its two classes
                fake = types.ModuleType("anthropic")
                fake.APIStatusError = type("APIStatusError", (Exception,), {})
                fake.APIConnectionError = type("APIConnectionError", (Exception,), {})
                sys.modules["anthropic"] = fake
            if job.get("claude_model"):
                t.CLAUDE_MODEL = job["claude_model"]
            return _ClaudeCodeClient(job["claude_exe"], job.get("claude_model", ""), job.get("work") or os.getcwd())
        if job.get("llm") == "claude":
            if not os.environ.get("ANTHROPIC_API_KEY"):
                say(error="ANTHROPIC_API_KEY")
                sys.exit(1)
            import anthropic
            if job.get("claude_model"):
                t.CLAUDE_MODEL = job["claude_model"]
            return anthropic.Anthropic()
        return t._OllamaClient(job.get("ollama_url") or t.OLLAMA_URL, job.get("ollama_model") or t.OLLAMA_MODEL)

    if job["task"] == "translate":
        src, tgt, context = job["source_lang"], job["target_lang"], job.get("context", "")
        client = make_client(job)
        # the analysis (names, glossary, domain) by Claude when the user asked for it (traduire.py's "auto")
        analysis_client = client
        if job.get("llm") == "local" and job.get("analysis_by_claude"):
            analysis_client = make_client(dict(job, llm=job.get("claude_kind") or "claude"))
        say(step="analysis")
        analysis = t.analyze_content(segments, analysis_client, src, tgt, context)
        say(step="translate")
        segments = t.translate_chunks(segments, analysis, client, src, tgt, context)
        if job.get("review", True):
            say(step="review")
            segments = t.review_translation(segments, analysis, client, src, tgt, context)
        say(step="consistency")
        segments = t.check_consistency(segments, analysis, client, src, tgt)
        say(step="glossary")
        segments = t.verify_glossary(segments, analysis, client, src, tgt)
        segments = t._clean_translation_artifacts(segments)
        segments = t._clear_same_lang_translations(segments, src, tgt)
        say(result={"segments": [asdict(s) for s in segments], "analysis": asdict(analysis)})
    elif job["task"] == "subtitles":
        subs = t.resegment(segments, job.get("target_lang") or "en")
        say(result={"cues": [[s.start, s.end, s.text] for s in subs]})
    elif job["task"] == "review":
        # the proofreading pass alone, on subtitles already cut: it shortens the ones marked too fast
        client = make_client(job)
        if job.get("max_cps"):
            t.MAX_CPS = job["max_cps"]      # the toolkit marks ⚠️ (to shorten) above this pace
        fields = ("summary", "glossary", "speakers_description", "tone", "domain")
        analysis = t.ContentAnalysis(**{k: v for k, v in (job.get("analysis") or {}).items() if k in fields})
        segments = t.review_translation(segments, analysis, client, job["source_lang"], job["target_lang"], job.get("context", ""))
        segments = t._clean_translation_artifacts(segments)
        say(result={"segments": [asdict(s) for s in segments]})
except SystemExit:
    raise
except Exception as ex:
    traceback.print_exc()
    say(error=f"{type(ex).__name__}: {ex}"[:400])
    sys.exit(1)
"""


def run_bridge(task, job, folder, on_message=None, python=None, env_extra=None):
    """Runs the toolkit on `job` (a dict) in a subprocess and returns its result dict.
    on_message(dict) receives each "@@" message and each printed line ({"line": …})."""
    folder = Path(folder)
    script = folder / "toolkit_bridge.py"
    script.write_text(TOOLKIT_BRIDGE, encoding="utf-8")
    job_file = folder / "toolkit_job.json"
    write_json(job_file, job)
    env = dict(os.environ, PYTHONIOENCODING="utf-8", PYTHONUNBUFFERED="1", **(env_extra or {}))
    proc = subprocess.Popen([python or toolkit_python(), str(script), str(job_file)], stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                            text=True, encoding="utf-8", errors="replace", env=env, **_popen_group_flags())
    task["proc"] = proc
    result, error, tail = None, "", []
    try:
        for line in proc.stdout:
            if task.get("cancelled"):
                _kill_proc(proc)
                break
            line = line.rstrip()
            if line.startswith("@@ "):
                try:
                    msg = json.loads(line[3:])
                except ValueError:
                    continue
                if "result" in msg:
                    result = msg["result"]
                elif "error" in msg:
                    error = msg["error"]
                elif on_message:
                    on_message(msg)
            else:
                if line.strip():
                    tail = (tail + [line.strip()])[-12:]
                if on_message:
                    on_message({"line": line})
        proc.wait()
    finally:
        if proc.stdout:
            proc.stdout.close()
        task["proc"] = None
    if task.get("cancelled"):
        raise Cancelled()
    if error == "ANTHROPIC_API_KEY":
        raise RuntimeError(_("ANTHROPIC_API_KEY is not set."))
    if proc.returncode != 0 or result is None:
        raise RuntimeError(error or " · ".join(tail)[-400:] or "traduire.py")
    return result


def ollama_answers(url):
    import urllib.request
    try:
        with urllib.request.urlopen(url.rstrip("/") + "/api/tags", timeout=5) as r:
            return r.status == 200
    except Exception:
        return False


def segments_from_tokens(tokens):
    """The tokens grouped by sentence, in the shape of traduire.py's segments:
    {index, start, end, text, text_tgt, words: [{word, start, end}]}. A passage without words
    closes the sentence."""
    segs, after_pause = [], True
    for t, d, f, s in tokens:
        if t is None:
            after_pause = True
            continue
        if segs and not after_pause and segs[-1]["_s"] == s:
            seg = segs[-1]
        else:
            seg = {"index": len(segs) + 1, "start": d, "end": f, "text": "", "text_tgt": "", "words": [], "_s": s}
            segs.append(seg)
        seg["words"].append({"word": t, "start": d, "end": f})
        seg["end"] = f
        after_pause = False
    for seg in segs:
        seg["text"] = _join_words([w["word"] for w in seg["words"]])
        del seg["_s"]
    return segs


def tokens_from_translation(segments, duration):
    """The translated text as tokens. The words of each segment are spread over the moments its
    original words are spoken (a share of the time by their length, the ends of sentences on
    the pauses), as monter.py reuses a translation: the positions are estimated."""
    words, sentence = [], 0
    for seg in segments:
        text = (seg.get("text_tgt") or "").strip()
        if not text:
            continue
        spans = []
        for w in seg.get("words") or []:
            try:
                a, b = float(w["start"]), float(w["end"])
            except (KeyError, TypeError, ValueError):
                continue
            if b > a:
                spans.append((a, b))
        moments = []
        for a, b in sorted(spans):
            if moments and a - moments[-1][1] < PAUSE_SPEECH:
                moments[-1][1] = max(moments[-1][1], b)
            else:
                moments.append([a, b])
        if not moments:
            moments = [[float(seg["start"]), float(seg["end"])]]
        for w, d, f in spread_words(words_of(text), moments):
            words.append([w, d, f, sentence])
            if _strength(w) == 2:
                sentence += 1
        sentence += 1
    words.sort(key=lambda w: w[1])
    return tokens_from_words(words, duration)


def tokens_in_edit(tokens, cuts):
    """The tokens of the edit on its own timeline: those inside a kept piece, shifted; a
    passage without words marks each join."""
    out, position = [], 0.0
    for k, c in enumerate(cuts):
        if k:
            out.append([None, round(position, 3), round(position, 3), -1])
        for t, d, f, s in tokens:
            if t is None:
                continue
            mid = (d + f) / 2.0
            if c["d"] <= mid <= c["f"]:
                out.append([t, round(max(d, c["d"]) - c["d"] + position, 3), round(min(f, c["f"]) - c["d"] + position, 3), s])
        position += c["f"] - c["d"]
    return out


def two_lines(text):
    """A cue of more than one line is cut at the space nearest its middle, after a punctuation
    mark when one is near (or at a CJK boundary when the language writes without spaces)."""
    if len(text) <= MAX_LINE:
        return text
    mid = len(text) / 2.0
    spaces = [i for i, c in enumerate(text) if c == " "]
    if spaces:
        best = min(spaces, key=lambda i: abs(i - mid) - (6 if text[i - 1] in PUNCTUATION else 0))
        return text[:best].rstrip() + "\n" + text[best + 1:].lstrip()
    cjk_cuts = [i for i in range(1, len(text)) if _is_cjk(text[i - 1]) or _is_cjk(text[i])]
    if not cjk_cuts:
        return text
    best = min(cjk_cuts, key=lambda i: abs(i - mid) - (6 if text[i - 1] in PUNCTUATION else 0))
    return text[:best] + "\n" + text[best:]


def simple_cues(tokens):
    """Subtitles when the toolkit is not there: a cue ends on a sentence end followed by a
    pause, on a pause of 2 s, at two lines of 42 characters or at 7 seconds."""
    cues, cur = [], None
    for t, d, f, s in tokens:
        if t is None:
            if cur:
                cues.append(cur)
            cur = None
            continue
        if cur:
            sep = "" if cur[2] and t and _is_cjk(cur[2][-1]) and _is_cjk(t[0]) else " "
            text = cur[2] + sep + t
            fresh = (d - cur[1] >= 2.0 or len(text) > 2 * MAX_LINE or f - cur[0] > MAX_CUE
                     or (s != cur[3] and (d - cur[1] >= 0.9 or len(cur[2]) >= 2 * MAX_LINE - 12)))
            if not fresh:
                cur[1], cur[2] = f, text
                continue
            cues.append(cur)
        cur = [d, f, t, s]
    if cur:
        cues.append(cur)
    out = []
    for k, (a, b, text, _s) in enumerate(cues):
        b = max(b, a + 1.0)
        if k + 1 < len(cues):
            b = min(b, cues[k + 1][0] - 0.08)
        out.append([round(a, 3), round(max(b, a + 0.3), 3), two_lines(text)])
    return out


def make_cues(tokens, language, toolkit, task, folder):
    """[[start, end, text], …]: traduire.py's re-segmentation when the toolkit is there, the
    plain cutting otherwise."""
    if toolkit:
        segments = segments_from_tokens(tokens)
        for seg in segments:
            seg["text_tgt"] = seg["text"]
        if segments:
            try:
                cues = run_bridge(task, {"task": "subtitles", "toolkit": toolkit, "segments": segments, "target_lang": language or "en"}, folder)["cues"]
                return [[float(a), float(b), str(text)] for a, b, text in cues if b > a and str(text).strip()]
            except Cancelled:
                raise
            except Exception:
                pass
    return simple_cues(tokens)


def srt_text(cues):
    blocks = []
    for k, (a, b, text) in enumerate(cues):
        clean = "\n".join(line.strip() for line in str(text).splitlines() if line.strip()) or "—"
        blocks.append(f"{k + 1}\n{hmsm(a).replace('.', ',')} --> {hmsm(b).replace('.', ',')}\n{clean}\n\n")
    return "".join(blocks)


def scale_style(style, width, height):
    """traduire._scale_style_for_video: libass scales with the picture, but a picture narrower
    than 16:9 (square, vertical) needs smaller letters for its lines to fit."""
    if width <= 0 or height <= 0 or width / height >= 16 / 9 - 0.05:
        return style
    ratio = width / (height * 16 / 9)

    def scale(m):
        name, val = m.group(1), int(m.group(2))
        return f"{name}={max(14 if name == 'FontSize' else 8, round(val * ratio))}"
    return re.sub(r"(FontSize|MarginV)=(\d+)", scale, style)


def filter_path(path):
    """A path inside an ffmpeg single-quoted filter option: forward slashes, colons escaped, and
    any apostrophe closed, escaped outside single quotes, and reopened ('O'\\''Connor')."""
    return str(path).replace("\\", "/").replace(":", "\\:").replace("'", "'\\\\\\''")


# Instagram-like captions (1.6.0): the style the short videos of 2025-2026 share — a few big words
# at a time in a heavy sans, white with a black outline, centred near the bottom of the picture
# (higher on a vertical one, above the band the apps cover), the spoken word in one accent
# colour (the app's stabilo yellow). Sizes are shares of the picture, so a vertical, a square and a landscape
# picture get the same look.
CAPTION_FONT = "Montserrat ExtraBold"   # bundled in packaging/fonts (OFL)
CAPTION_WORDS = 4                       # words per card at most
CAPTION_CHARS = 26                      # characters per card at most (long words make shorter cards)
CAPTION_PAUSE = 0.8                     # a pause this long ends a card
CAPTION_HOLD = 0.5                      # how long a card stays after its last word, when nothing follows
CAPTION_ACCENT = "&H4AE8FF&"            # STABILO #ffe84a as ASS blue-green-red


def caption_cards(tokens):
    """The words of the edit grouped into cards: [[(text, start, end), …], …]. A card ends on a
    join, at a sentence end, on a pause, at CAPTION_WORDS words or CAPTION_CHARS characters."""
    cards, card, chars, last = [], [], 0, None
    for t, d, f, sidx in tokens:
        if t is None:
            if card:
                cards.append(card)
            card, chars, last = [], 0, None
            continue
        word = re.sub(r"[{}\\]", "", t).strip()
        if not word:
            continue
        if card and (sidx != last[3] or d - last[2] > CAPTION_PAUSE or len(card) >= CAPTION_WORDS
                     or chars + 1 + len(word) > CAPTION_CHARS or last[0].rstrip()[-1:] in ".!?…"):
            cards.append(card)
            card, chars = [], 0
        card.append((word, d, f))
        chars += len(word) + (1 if chars else 0)
        last = (word, d, f, sidx)
    if card:
        cards.append(card)
    return cards


def _ass_time(t):
    cs = max(0, int(round(max(0.0, t) * 100)))
    h, r = divmod(cs, 360000)
    m, r = divmod(r, 6000)
    s, c = divmod(r, 100)
    return f"{h}:{m:02d}:{s:02d}.{c:02d}"


def captions_ass(tokens, width, height):
    """An ASS subtitle file of Instagram-like captions for the words given (on the edit's
    timeline): one event per spoken word, showing its card with that word in the accent colour."""
    W, H = (width, height) if width > 0 and height > 0 else (1280, 720)
    size = max(18, round(0.065 * min(W, H)))
    outline, shadow = max(2, round(size * 0.08)), max(1, round(size * 0.06))
    # near the bottom, like subtitles, so the cards never cover a face framed in the middle; higher
    # only on a vertical picture, above the band the apps lay over a Reel (about a quarter)
    ml, mv = round(0.08 * W), round((0.24 if H > W * 1.2 else 0.10) * H)
    L = ["[Script Info]", "ScriptType: v4.00+", f"PlayResX: {W}", f"PlayResY: {H}", "WrapStyle: 0", "ScaledBorderAndShadow: yes", "",
         "[V4+ Styles]",
         "Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, "
         "ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding",
         f"Style: Captions,{CAPTION_FONT},{size},&H00FFFFFF,&H00FFFFFF,&H00000000,&H80000000,0,0,0,0,100,100,0,0,1,{outline},{shadow},2,{ml},{ml},{mv},1",
         "", "[Events]", "Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text"]
    cards = caption_cards(tokens)
    prev_end = 0.0
    for k, card in enumerate(cards):
        start = max(card[0][1], prev_end)
        next_start = cards[k + 1][0][1] if k + 1 < len(cards) else None
        end = card[-1][2] + CAPTION_HOLD
        if next_start is not None:
            end = min(end, next_start)
        end = max(end, card[-1][2], start + 0.01 * len(card))
        at = start
        for i, (word, d, f) in enumerate(card):
            a = at
            b = card[i + 1][1] if i + 1 < len(card) else end
            b = max(b, a + 0.05)
            if next_start is not None and next_start > a + 0.01:
                b = min(b, next_start)
            at = b
            parts = []
            for j, (w, _d, _f) in enumerate(card):
                styled = ("{\\c" + CAPTION_ACCENT + "}" + w + "{\\c&HFFFFFF&}") if j == i else w
                if j > 0 and not (_is_cjk(card[j - 1][0][-1]) and _is_cjk(w[0])):
                    parts.append(" ")
                parts.append(styled)
            text = "".join(parts)
            L.append(f"Dialogue: 0,{_ass_time(a)},{_ass_time(b)},Captions,,0,0,0,,{text}")
        prev_end = at
    return "\n".join(L) + "\n"


# ---- the subtitle editor: cues on the timeline of the whole file, kept in the project ----
MAX_CPS = 22                  # characters a second a subtitle must not exceed (the toolkit's 17 is its target, harsh as a limit)
CPS_TARGET = 17               # traduire.MAX_CPS: comfortable reading; above it the pace is shown amber, above MAX_CPS red
MIN_CUE = 1.0                 # traduire.MIN_DURATION_SEC
NUDGE = 0.1                   # what one press of a timing button moves, in seconds


def clock(t):
    """A time for the editor: 1:02.345, with the hours when there are some."""
    ms = int(round(max(0.0, t) * 1000))
    h, r = divmod(ms, 3600000)
    m, r = divmod(r, 60000)
    s, ms = divmod(r, 1000)
    return f"{h}:{m:02d}:{s:02d}.{ms:03d}" if h else f"{m}:{s:02d}.{ms:03d}"


def parse_clock(text):
    """1:02.345, 62.3 or 0:01:02,345 → seconds; None when it is not a time."""
    text = text.strip().replace(",", ".")
    if not re.fullmatch(r"(\d+:){0,2}\d+(\.\d*)?", text):
        return None
    value = 0.0
    for part in text.split(":"):
        value = value * 60 + float(part or 0)
    return value


def cue_issues(cues, k):
    """What is wrong with a subtitle's shape and timing, for the editor: [(level, text)], the
    level "bad" or "warn". The pace has its own colour (pace_level)."""
    a, b, text = cues[k]
    lines = text.split("\n")
    longest = max(len(line) for line in lines)
    dur = b - a
    out = []
    if longest > MAX_LINE:
        out.append(("bad", _("A line of %1 characters (the limit is %2)", longest, MAX_LINE)))
    if len(lines) > 2:
        out.append(("bad", _("%1 lines", len(lines))))
    if k + 1 < len(cues) and b > cues[k + 1][0] + 0.001:
        out.append(("bad", _("Overlaps the next subtitle")))
    if dur > MAX_CUE + 0.05:
        out.append(("warn", _("Longer than %1 s", int(MAX_CUE))))
    if dur < MIN_CUE - 0.05:
        out.append(("warn", _("Shorter than %1 s", int(MIN_CUE))))
    return out


def cue_pace(cue):
    a, b, text = cue
    return len(" ".join(text.split("\n"))) / (b - a) if b > a else 0.0


def pace_level(cue):
    """0 comfortable (up to CPS_TARGET), 1 fast (up to MAX_CPS), 2 too fast."""
    pace = cue_pace(cue)
    return 2 if pace > MAX_CPS + 0.5 else (1 if pace > CPS_TARGET + 0.5 else 0)


def pace_note(cue):
    pace, level = cue_pace(cue), pace_level(cue)
    if level == 2:
        return _("Too fast: %1 characters a second (the limit is %2)", round(pace), MAX_CPS)
    if level == 1:
        return _("Fast: %1 characters a second (comfortable up to %2)", round(pace), CPS_TARGET)
    return ""


PACE_COLOURS = ("#2e7d32", "#b26a00", "#b3261e")     # green, amber, red, on the paper


def cue_at(cues, t):
    """The subtitle shown at an instant, or -1."""
    for k, (a, b, _text) in enumerate(cues):
        if a <= t < b:
            return k
    return -1


def words_during(tokens, a, b):
    """The words spoken between two instants (their middle inside): the original beside a cue."""
    return " ".join(t for t, d, f, _s in tokens if t is not None and a <= (d + f) / 2.0 <= b)


def cues_in_edit(cues, cuts):
    """The subtitles of the edit on its own timeline: each one trimmed to the kept pieces and
    shifted; what a cut leaves of a cue is dropped when it is less than half of it and under a
    second, the two halves of a cue around a join are made one again."""
    out, position = [], 0.0
    cues = sorted(cues)
    for c in cuts:
        for a, b, text in cues:
            lo, hi = max(a, c["d"]), min(b, c["f"])
            if hi > lo and hi - lo >= min(1.0, (b - a) * 0.5):
                start, end = round(lo - c["d"] + position, 3), round(hi - c["d"] + position, 3)
                if out and out[-1][2] == text and start - out[-1][1] < 0.15:
                    out[-1][1] = end
                else:
                    out.append([start, end, text])
        position += c["f"] - c["d"]
    return out


# ------------------------------------------------------------------------------------------
# The cuts
# ------------------------------------------------------------------------------------------

def margins(fade):
    before = min(max(fade * 0.6, 0.15), 0.5)
    after = min(max(fade * 0.8, 0.25), 0.6)
    return before, after, max(before, after) + 0.25


def quiet_point(sound, a, b, aim):
    """The quietest instant of [a, b] nearest to `aim`."""
    aim = min(max(aim, a), b)
    if b - a < 0.03 or sound is None:
        return aim
    sr = sound.samplerate
    step = max(1, int(sr * 0.010))
    start = max(0, int((a - 0.015) * sr))
    end = min(sound.frames, int((b + 0.015) * sr))
    if end - start < step * 3:
        return aim
    sound.seek(start)
    x = sound.read(end - start, dtype="float32", always_2d=True).mean(axis=1)
    n = len(x) // step
    if n < 3:
        return aim
    e = np.sqrt((x[:n * step].reshape(n, step) ** 2).mean(axis=1) + 1e-12)
    e = np.convolve(e, np.ones(3) / 3.0, mode="same")
    t = (start + (np.arange(n) + 0.5) * step) / sr
    inside = (t >= a) & (t <= b)
    if not inside.any():
        return aim
    threshold = max(float(e[inside].min()) * 2.0, 1e-4)
    quiet = inside & (e <= threshold)
    if not quiet.any():
        return aim
    tq = t[quiet]
    return float(tq[int(np.argmin(np.abs(tq - aim)))])


def clean_ranges(ranges, n):
    raw = []
    for p in ranges:
        try:
            i, j = int(p[0]), int(p[1])
        except (TypeError, ValueError, IndexError):
            continue
        i, j = max(0, min(i, j)), min(n - 1, max(i, j))
        if i <= j:
            raw.append((i, j))
    clean = []
    for i, j in sorted(raw):
        if clean and i <= clean[-1][1] + 1:
            clean[-1] = (clean[-1][0], max(j, clean[-1][1]))
        else:
            clean.append((i, j))
    return clean


def complement(clean, n):
    rest, start = [], 0
    for i, j in clean:
        if i > start:
            rest.append((start, i - 1))
        start = j + 1
    if start < n:
        rest.append((start, n - 1))
    return rest


# Where a cut goes. The times of the words (Whisper's especially) are off by a tenth of a second
# or more, and they touch: the end of a word is the start of the next. A cut placed on those times
# lands in the voice. So each cut looks for the true dip of the sound around that time: from the
# middle of the word on one side to the middle of the word on the other (at most CUT_REACH, more
# into a passage without words), and takes the quietest instant there, a little closer to the
# expected place when two are about as quiet (CUT_PULL dB per second away from it). Below the
# room's own level (the floor of the few seconds around + CUT_FLOOR_ROOM), everything counts as
# silence, so the nearest silent instant wins.
CUT_REACH = 0.4
CUT_REACH_PAUSE = 1.0
CUT_PULL = 15.0
CUT_FLOOR_ROOM = 4.0
CUT_KEPT_SILENCE = 0.20


def _levels(sound, a, b, step=0.01):
    """(times, dB) of the sound between a and b in frames of `step`, smoothed over three frames."""
    sr = sound.samplerate
    hop = max(1, int(sr * step))
    start = max(0, int(a * sr))
    end = min(sound.frames, int(b * sr))
    if end - start < hop * 3:
        return None, None
    sound.seek(start)
    x = sound.read(end - start, dtype="float32", always_2d=True).mean(axis=1)
    n = len(x) // hop
    e = (x[:n * hop].reshape(n, hop) ** 2).mean(axis=1)
    e = np.convolve(e, np.ones(3) / 3.0, mode="same")
    return (start + (np.arange(n) + 0.5) * hop) / sr, 10.0 * np.log10(e + 1e-12)


def room_floor(sound, t):
    """The level of the room around t: the 10th percentile of the 10 ms levels over 4 seconds."""
    _t, db = _levels(sound, max(0.0, t - 2.0), t + 2.0)
    return float(np.percentile(db, 10)) if db is not None else -90.0


def cut_point(sound, lo, hi, aim, kept=None):
    """The quietest instant of [lo, hi], pulled towards `aim`; everything at the room's level is silence.
    `kept` (a, b): the span of a word that is kept. Inside it only a true silence counts (quiet over
    CUT_KEPT_SILENCE): the closure of a consonant (the « t » of « posi-tion ») is a dip of a few
    hundredths and would take the end of the word away."""
    aim = min(max(aim, lo), hi)
    if sound is None or hi - lo < 0.03:
        return aim
    pad = CUT_KEPT_SILENCE if kept else 0.0
    t, db = _levels(sound, max(0.0, lo - pad), hi + pad)
    if t is None:
        return aim
    if kept:
        w = int(round(CUT_KEPT_SILENCE / 0.01)) | 1
        if len(db) >= w:
            # a closing (highest then lowest over the window): dips shorter than the window are
            # filled, longer silences keep their level and their edges
            win = np.lib.stride_tricks.sliding_window_view
            held = win(np.pad(db, w // 2, mode="edge"), w).max(axis=1)
            held = win(np.pad(held, w // 2, mode="edge"), w).min(axis=1)
            inside = (t > kept[0]) & (t < kept[1])
            db = np.where(inside, held, db)
    keep = (t >= lo) & (t <= hi)
    if not keep.any():
        return aim
    t, db = t[keep], db[keep]
    floor = room_floor(sound, aim) + CUT_FLOOR_ROOM
    cost = np.maximum(db, floor) + CUT_PULL * np.abs(t - aim)
    return float(t[int(np.argmin(cost))])


def _into(token, side_pause_reach=CUT_REACH_PAUSE):
    """How far a cut may look into this token: half a word (CUT_REACH at most), more into a pause."""
    length = max(0.0, token[2] - token[1])
    if token[0] is None:
        return min(side_pause_reach, length)
    return min(CUT_REACH, length / 2.0)


# The words at the cuts, placed on the sound. Whisper's word times are often early or late by a
# tenth of a second or more, so a cut between two words can take a syllable of the kept one
# (« position » lost its « -tion »). At the export, the few words around each cut are aligned on
# the sound by a wav2vec2 model (CTC, one per language, Apache-2.0, converted to ONNX and int8):
# the cut is then searched between the true end of one word and the true start of the next,
# ALIGN_END_MARGIN after the end of a kept word and ALIGN_START_MARGIN before its start (the
# start of a word needs more: its first consonant comes before the frame the model marks).
# Measured on 2 × 200 removals judged by whisper large-v3 (docs/NOTES.md): 13 % and 5 % fewer
# word errors around the joins. Without the model or onnxruntime, the cuts are those of 1.13.4.
ALIGN_RELEASE = "https://github.com/funkypitt/readers-video-editor/releases/download/align-models-1/"
# language → (file stem, SHA-256 of the .onnx): jonatasgrosman/wav2vec2-large-xlsr-53-<language>
# (Apache-2.0), exported to ONNX and quantised to int8 (tools/export_align_model.py)
ALIGN_MODELS = {
    "en": ("wav2vec2-xlsr53-en-int8", "6ce94799436b9475164fab6164f4124b2531294705b8ac7725e3610ef469457d"),
    "fr": ("wav2vec2-xlsr53-fr-int8", "25f947c2e9549652c418660eee596081b19187407700580ccafbb492768cbaed"),
    "de": ("wav2vec2-xlsr53-de-int8", "59591f5fb3ac85945014c0cd46cf943724976edc14ba01da0ef34bdf2e66dff6"),
    "es": ("wav2vec2-xlsr53-es-int8", "f6dded210832f301cae63634be57a4ffb04d804b8c1fadf53135b02d8239303c"),
    "pt": ("wav2vec2-xlsr53-pt-int8", "abdc4a6a073d793932dc2110d369866bdd3362d4b365920bbd6d2e990441aa27"),
}
ALIGN_SIZE = "320 MB"
ALIGN_DIR = os.path.join(MODELS_DIR, "align")
ALIGN_END_MARGIN = 0.04
ALIGN_START_MARGIN = 0.12
ALIGN_CONTEXT = 4          # words on each side of the cut given to the model
ALIGN_STRIDE = 320         # samples of 16 kHz sound per frame of the model


def align_runtime():
    """onnxruntime, from the Python at hand or the app's own environment (faster-whisper brings it)."""
    whisper_available()
    try:
        import onnxruntime  # noqa: F401
        return True
    except Exception:
        return False


def align_files(lang):
    stem = (ALIGN_MODELS.get(lang) or (None,))[0]
    if not stem:
        return None
    return os.path.join(ALIGN_DIR, stem + ".onnx"), os.path.join(ALIGN_DIR, stem + ".json")


def align_ready(lang):
    files = align_files(lang)
    return bool(files) and all(os.path.isfile(f) for f in files) and align_runtime()


def download_align_model(lang, task=None, say=None):
    """The model of a language, once, from the app's GitHub release; checked by its SHA-256."""
    files = align_files(lang)
    if not files:
        return False
    os.makedirs(ALIGN_DIR, exist_ok=True)
    import urllib.request
    stem, sha = ALIGN_MODELS[lang]
    for path in (files[1], files[0]):
        if os.path.isfile(path):
            continue
        part = path + ".part"
        req = urllib.request.Request(ALIGN_RELEASE + os.path.basename(path), headers={"User-Agent": APP + "/" + VERSION})
        h = hashlib.sha256()
        with https_open(req, timeout=120) as r, open(part, "wb") as f:
            total = int(r.headers.get("Content-Length") or 0)
            got = 0
            while True:
                if task is not None and task.get("cancelled"):
                    raise Cancelled()
                chunk = r.read(1 << 20)
                if not chunk:
                    break
                f.write(chunk)
                h.update(chunk)
                got += len(chunk)
                if say and total > 1e6:
                    say(_("Downloading the model that places the words (%1, once)… %2 %", ALIGN_SIZE, int(got * 100 / total)))
        if path.endswith(".onnx") and h.hexdigest() != sha:
            os.unlink(part)
            raise RuntimeError("SHA-256")
        if path.endswith(".json"):
            cfg_check = read_json(part)
            if not isinstance(cfg_check, dict) or "labels" not in cfg_check or "blank" not in cfg_check:
                os.unlink(part)
                raise RuntimeError("align config")
        os.replace(part, path)
    return True


class WordAligner:
    """Forced alignment of a few words on a stretch of 16 kHz sound."""

    def __init__(self, lang):
        import onnxruntime as ort
        onnx, cfg = align_files(lang)
        with open(cfg, encoding="utf-8") as f:
            c = json.load(f)
        self.blank = c["blank"]
        self.index = {ch: k for k, ch in enumerate(c["labels"]) if ch and len(ch) == 1 and k != self.blank}
        o = ort.SessionOptions()
        o.intra_op_num_threads = max(1, min(4, (os.cpu_count() or 2) - 1))
        self.session = ort.InferenceSession(onnx, o, providers=["CPUExecutionProvider"])

    def letters(self, word):
        out = []
        for c in word.lower().replace("’", "'"):
            for d in (c,) if c in self.index else {"œ": "oe", "æ": "ae", "ß": "ss"}.get(c, unicodedata.normalize("NFKD", c)):
                if d in self.index and d not in "|-":
                    out.append(self.index[d])
        return out

    def viterbi(self, lp, seq):
        T, S = lp.shape[0], 2 * len(seq) + 1
        ext = np.full(S, self.blank)
        ext[1::2] = seq
        neg = -1e30
        skip = np.zeros(S, bool)
        for s in range(3, S, 2):
            skip[s] = ext[s] != ext[s - 2]
        dp = np.full(S, neg)
        dp[0] = lp[0, self.blank]
        dp[1] = lp[0, ext[1]]
        back = np.zeros((T, S), np.int8)
        cols = np.arange(S)
        for t in range(1, T):
            b = np.concatenate([[neg], dp[:-1]])
            c = np.where(skip, np.concatenate([[neg, neg], dp[:-2]]), neg)
            m = np.stack([dp, b, c])
            k = m.argmax(0)
            dp = m[k, cols] + lp[t, ext]
            back[t] = k
        s = S - 1 if dp[S - 1] >= dp[S - 2] else S - 2
        path = np.zeros(T, int)
        for t in range(T - 1, -1, -1):
            path[t] = s
            s -= int(back[t, s])
        return path

    def align(self, wave, words):
        """(start, end) in seconds inside `wave` for each word, None where it has no letter."""
        bar = self.index.get("|")
        seq, owner = [], []
        for wi, w in enumerate(words):
            s = self.letters(w)
            if not s:
                continue
            if bar is not None and seq:
                seq.append(bar)
                owner.append(-1)
            seq += s
            owner += [wi] * len(s)
        if not seq:
            return [None] * len(words)
        x = (wave - wave.mean()) / (wave.std() + 1e-5)
        lp = self.session.run(None, {"wave": x[None].astype(np.float32)})[0][0]
        if lp.shape[0] < 2 * len(seq) + 1:
            return [None] * len(words)
        first, last = {}, {}
        for t, st in enumerate(self.viterbi(lp, seq)):
            if st % 2 == 1 and owner[(st - 1) // 2] >= 0:
                wi = owner[(st - 1) // 2]
                first.setdefault(wi, t)
                last[wi] = t
        fr = ALIGN_STRIDE / 16000.0
        return [(first[k] * fr, (last[k] + 1) * fr) if k in first else None for k in range(len(words))]


def cut_joins(tokens, ranges, inverse=False):
    """The k where a cut falls between word k and word k + 1 (two words, one kept and one not)."""
    n = len(tokens)
    clean = clean_ranges(ranges, n)
    if inverse:
        clean = complement(clean, n)
    out = set()
    for i, j in clean:
        if i > 0 and tokens[i - 1][0] and tokens[i][0]:
            out.add(i - 1)
        if j < n - 1 and tokens[j][0] and tokens[j + 1][0]:
            out.add(j)
    return sorted(out)


def _join_key(tokens, k):
    return f"{k}|{tokens[k][0]}|{tokens[k + 1][0]}|{tokens[k][1]:.2f}"


def load_bounds(project_dir, tokens, lang):
    """The joins already placed for this project: {k: (end of word k, start of word k + 1)}."""
    try:
        with open(Path(project_dir) / "align.json", encoding="utf-8") as f:
            saved = json.load(f)
    except Exception:
        return {}
    if saved.get("language") != lang or saved.get("model") != (ALIGN_MODELS.get(lang) or ("",))[0]:
        return {}
    out = {}
    for k in range(len(tokens) - 1):
        v = saved.get("joins", {}).get(_join_key(tokens, k)) if tokens[k][0] and tokens[k + 1][0] else None
        if v:
            out[k] = tuple(v)
    return out


def place_joins(project_dir, wav, tokens, ks, lang, task=None, say=None):
    """Aligns the words around the joins `ks` not placed yet; keeps them in align.json."""
    path = Path(project_dir) / "align.json"
    try:
        with open(path, encoding="utf-8") as f:
            saved = json.load(f)
    except Exception:
        saved = {}
    model = ALIGN_MODELS[lang][0]
    if saved.get("language") != lang or saved.get("model") != model:
        saved = {"language": lang, "model": model, "joins": {}}
    todo = [k for k in ks if _join_key(tokens, k) not in saved["joins"]]
    if todo:
        import soundfile as sf
        aligner = WordAligner(lang)
        with sf.SoundFile(str(wav)) as snd:
            sr = snd.samplerate
            for n, k in enumerate(todo):
                if task is not None and task.get("cancelled"):
                    raise Cancelled()
                if say:
                    say(_("Placing the cuts on the words… %1 / %2", n + 1, len(todo)))
                # the words that follow each other around the join, never across a passage without words
                lo_m = k
                while lo_m > 0 and k - lo_m < ALIGN_CONTEXT and tokens[lo_m - 1][0]:
                    lo_m -= 1
                hi_m = k + 1
                while hi_m < len(tokens) - 1 and hi_m - k - 1 < ALIGN_CONTEXT and tokens[hi_m + 1][0]:
                    hi_m += 1
                idx = list(range(lo_m, hi_m + 1))
                a = max(0.0, tokens[idx[0]][1] - 0.4)
                b = tokens[idx[-1]][2] + 0.4
                snd.seek(int(a * sr))
                x = snd.read(max(1, int((b - a) * sr)), dtype="float32", always_2d=True).mean(axis=1)
                if sr != 16000:
                    continue
                # wav2vec2 CTC labels hold letters, not digits: skip joins bordering numerals so
                # neighbouring words are not stretched across the spoken number
                if any(ch.isdigit() for ch in (tokens[k][0] or "") + (tokens[k + 1][0] or "")):
                    saved["joins"][_join_key(tokens, k)] = None
                    continue
                spans = dict(zip(idx, aligner.align(x, [tokens[m][0] for m in idx])))
                e, s = spans.get(k), spans.get(k + 1)
                # a sound that the model cannot place (music, another voice): no join, the usual search
                if (e is not None and s is not None and e[1] <= s[0] + 0.3
                        and abs(a + e[1] - tokens[k][2]) < 1.0 and abs(a + s[0] - tokens[k + 1][1]) < 1.0):
                    saved["joins"][_join_key(tokens, k)] = [round(a + e[1], 3), round(a + s[0], 3)]
                else:
                    saved["joins"][_join_key(tokens, k)] = None
        write_json(path, saved)
    return load_bounds(project_dir, tokens, lang)


def compute_cuts(wav, tokens, ranges, fade, duration, inverse=False, estimated=False, removed=None, passage_fade=0.0, bounds=None):
    """Ranges of tokens [i, j] → pieces kept {d, f, fi, fo, vi, vo, passage, range} in seconds.
    `removed` marks the tokens struck out on purpose inside what is kept: a join over struck words
    only is a removal. A join over text left unhighlighted (the keep mode) goes from one passage to
    another (`passage` on the piece after it); with `passage_fade` > 0 those joins, and the end of
    the edit, fade to black (vi / vo)."""
    n = len(tokens)
    clean = clean_ranges(ranges, n)
    if inverse:
        clean = complement(clean, n)
    if not clean:
        return []
    end_media = duration if duration > 0 else tokens[-1][2]

    def between(a, b):
        """True when the tokens a..b (what lies between two kept ranges) hold unhighlighted text."""
        if inverse or b < a:
            return False
        return removed is None or not all(removed[a:b + 1])
    play = ESTIMATED_PLAY if estimated else 0.0
    sound = None
    if wav and Path(wav).exists():
        try:
            import soundfile as sf
            sound = sf.SoundFile(str(wav))
        except Exception:
            sound = None
    cuts = []
    try:
        for idx, (i, j) in enumerate(clean):
            d_raw, f_raw = tokens[i][1], tokens[j][2]
            passage = idx > 0 and between(clean[idx - 1][1] + 1, i - 1)
            fade_in = passage and passage_fade > 0
            fade_out = passage_fade > 0 and not inverse and (idx == len(clean) - 1 or between(j + 1, clean[idx + 1][0] - 1))
            fade_before = passage_fade if fade_in else fade
            fade_after = passage_fade if fade_out else fade
            # the start: between the middle of the token before and the middle of the first kept one;
            # a little air is kept before the voice when there was some (a passage without words,
            # or a silence between two words)
            if i == 0:
                d = 0.0
            else:
                before = tokens[i - 1]
                gap = min(CUT_REACH_PAUSE, max(0.0, d_raw - before[2]))
                lo = max(0.0, d_raw - gap - _into(before) - play)
                hi = min(f_raw, d_raw + _into(tokens[i], 0.5 * CUT_REACH_PAUSE) + play)
                air = margins(fade_before)[0]
                aim = d_raw - (air if before[0] is None else min(air, gap))
                d = cut_point(sound, lo, hi, aim, kept=None if tokens[i][0] is None else (d_raw, tokens[i][2]))
                if bounds and (i - 1) in bounds:
                    # the words placed on the sound: between the end of the one before and the start of this one
                    e, s = bounds[i - 1]
                    hi = max(0.0, s - ALIGN_START_MARGIN)
                    lo = max(0.0, min(hi, e))
                    d = cut_point(sound, lo, hi, (lo + hi) / 2.0)
            # the end, the same way after the last kept token
            if j == n - 1:
                f = end_media
            else:
                after = tokens[j + 1]
                gap = min(CUT_REACH_PAUSE, max(0.0, after[1] - f_raw))
                lo = max(d, f_raw - _into(tokens[j], 0.5 * CUT_REACH_PAUSE) - play)
                hi = min(end_media, f_raw + gap + _into(after) + play)
                air = margins(fade_after)[1]
                aim = f_raw + (air if after[0] is None else min(air, gap))
                f = cut_point(sound, lo, hi, aim, kept=None if tokens[j][0] is None else (tokens[j][1], f_raw))
                if bounds and j in bounds:
                    e, s = bounds[j]
                    lo = e + ALIGN_END_MARGIN
                    hi = max(lo, s)
                    f = cut_point(sound, max(lo, d + 0.05), max(hi, d + 0.05), (lo + hi) / 2.0)
            if inverse and i == 0:
                d = 0.0
            if inverse and j == n - 1:
                f = end_media
            if cuts and d < cuts[-1]["f"]:
                # the two cuts crossed over a short removal: one cut, at the quietest instant between them
                if f - cuts[-1]["d"] < 0.10:
                    cuts[-1]["f"] = max(cuts[-1]["f"], f)
                    cuts[-1]["range"][1] = j
                    cuts[-1]["vo"] = bool(fade_out)
                    continue
                lo, hi = d, cuts[-1]["f"]
                middle = cut_point(sound, lo, hi, (lo + hi) / 2.0)
                middle = min(max(middle, cuts[-1]["d"] + 0.05), max(cuts[-1]["d"] + 0.05, f - 0.05))
                cuts[-1]["f"] = d = middle
            if f - d < 0.05:
                continue
            if fade_before > 0:
                fi = min(max(d_raw - d, 0.03), fade_before)
            else:
                fi = ANTI_CLICK
            if fade_after > 0:
                fo = min(max(f - f_raw, 0.03), fade_after)
            else:
                fo = ANTI_CLICK
            # never a fade from black at the very start: the first frame is the thumbnail the social networks show
            cuts.append({"d": d, "f": f, "fi": fi, "fo": fo, "range": [i, j], "passage": passage,
                         "vi": bool(fade_in and cuts), "vo": bool(fade_out)})
    finally:
        if sound is not None:
            sound.close()
    for c in cuts:
        half = (c["f"] - c["d"]) / 2.0
        c["d"], c["f"] = round(c["d"], 3), round(c["f"], 3)
        c["fi"] = round(min(c["fi"], half), 3)
        c["fo"] = round(min(c["fo"], half), 3)
    return cuts


# ------------------------------------------------------------------------------------------
# The sound of the edit: one track, the pieces joined by a short crossfade
# ------------------------------------------------------------------------------------------
# Two pieces that each fade out and in leave a hole in the room's own sound at every join; an
# editor crosses them instead. The sound of the edit is made in one go from the decoded sound of
# the original: at each straight join the end of one piece and the start of the next overlap over
# SOUND_FADE (equal power: sin / cos, no dip in level), centred on the join, so the length of the
# edit does not change. A join with a fade (to black, between two passages) keeps its fades.

def audio_offset(source):
    """Where the sound starts against the file's own clock (the pictures' -ss), in seconds."""
    fp = ffprobe_exe()
    if fp:
        try:
            r = subprocess.run([fp, "-v", "error", "-select_streams", "a:0", "-show_entries", "stream=start_time:format=start_time",
                                "-of", "json", str(source)], capture_output=True, text=True, timeout=60, **_RUN_FLAGS)
            info = json.loads(r.stdout or "{}")
            a = float((info.get("streams") or [{}])[0].get("start_time") or 0.0)
            f = float((info.get("format") or {}).get("start_time") or 0.0)
            return max(-1.0, min(1.0, a - f))
        except Exception:
            return 0.0
    return 0.0


def decode_sound(task, source, target, rate=None, channels=None):
    """The whole sound of the file as 32-bit float RF64 WAV (no 4 GB limit), to be read at any place.
    (Not W64: ffmpeg labels its float W64 as integers, and libsndfile then reads noise.)"""
    cmd = [ffmpeg_exe(), "-y", "-i", str(source), "-vn", "-map", "0:a:0", "-c:a", "pcm_f32le"]
    if rate:
        cmd += ["-ar", str(rate)]
    if channels:
        cmd += ["-ac", str(channels)]
    cmd += ["-rf64", "always", "-f", "wav", str(target)]
    _run_ffmpeg(cmd, task, str(Path(target).with_suffix(".log")))


def crossfades(cuts, lengths, sr):
    """Half the crossfade, in samples, at each join: none where a fade is asked (vo / vi)."""
    out = []
    for k in range(len(cuts) - 1):
        if cuts[k].get("vo") or cuts[k + 1].get("vi"):
            out.append(0)
            continue
        h = int(round(SOUND_FADE * sr / 2.0))
        out.append(max(0, min(h, int(lengths[k] * sr) // 4, int(lengths[k + 1] * sr) // 4)))
    return out


def edit_sound(task, decoded, cuts, lengths, target, offset=0.0, share=(0.0, 1.0)):
    """Writes the sound of the edit to `target` (float RF64 WAV): piece k is `lengths[k]` seconds of the
    original from cuts[k]["d"], crossfaded with its neighbours (see crossfades) or faded in and out
    (fi / fo, raised cosine) where the join has a fade."""
    import soundfile as sf
    with sf.SoundFile(str(decoded)) as src:
        sr, ch, frames = src.samplerate, src.channels, src.frames
        n = len(cuts)
        half = crossfades(cuts, lengths, sr)
        total = max(1, sum(int(round(L * sr)) for L in lengths))
        written = 0
        block = sr * 10

        def read(a, b):
            x = np.zeros((b - a, ch), dtype=np.float32)
            lo, hi = max(a, 0), min(b, frames)
            if hi > lo:
                src.seek(lo)
                x[lo - a:hi - a] = src.read(hi - lo, dtype="float32", always_2d=True)
            return x

        with sf.SoundFile(str(target), "w", samplerate=sr, channels=ch, subtype="FLOAT", format="RF64") as dst:
            pending = None                      # the faded tail of the piece before, to lay under this head
            for k, c in enumerate(cuts):
                if task.get("cancelled"):
                    raise Cancelled()
                d = int(round((c["d"] - offset) * sr))
                L = int(round(lengths[k] * sr))
                hin = half[k - 1] if k > 0 else 0
                hout = half[k] if k < n - 1 else 0
                fi = max(1, int(c["fi"] * sr))
                fo = max(1, int(c["fo"] * sr))
                a, b = d - hin, d + L + hout
                span = b - a
                keep_from = span - 2 * hout     # from here the samples wait for the next piece
                tail = np.zeros((2 * hout, ch), dtype=np.float32) if hout else None
                pos = a
                while pos < b:
                    e = min(b, pos + block)
                    x = read(pos, e)
                    i = np.arange(pos - a, e - a, dtype=np.float64)
                    if hin:
                        g = np.sin(0.5 * np.pi * np.clip((i + 0.5) / (2 * hin), 0.0, 1.0))
                    else:
                        g = 0.5 - 0.5 * np.cos(np.pi * np.clip(i / fi, 0.0, 1.0))
                    if hout:
                        g *= np.sin(0.5 * np.pi * np.clip((span - i - 0.5) / (2 * hout), 0.0, 1.0))
                    else:
                        g *= 0.5 - 0.5 * np.cos(np.pi * np.clip((span - i) / fo, 0.0, 1.0))
                    y = x * g[:, None].astype(np.float32)
                    if pending is not None and i[0] < 2 * hin:
                        m = int(min(len(y), 2 * hin - i[0]))
                        y[:m] += pending[int(i[0]):int(i[0]) + m]
                    now = i < keep_from
                    dst.write(y[now])
                    written += int(now.sum())
                    if tail is not None and not now.all():
                        rest = y[~now]
                        start = int(i[~now][0] - keep_from)
                        tail[start:start + len(rest)] = rest
                    pos = e
                    task["progress"] = share[0] + (share[1] - share[0]) * min(written / total, 1.0)
                pending = tail


def on_frames(cuts, fps, duration=0.0):
    """The cuts moved to the nearest picture (a few hundredths of a second at most), so that each
    piece holds a whole number of pictures: the edit then lasts exactly what the cuts say, and the
    subtitles, the log and the edit list stay true to the end."""
    if not fps or fps <= 0:
        return cuts
    fps = min(120.0, max(1.0, float(fps)))
    out, last = [], 0
    end = max(1, int(duration * fps + 1e-6)) if duration > 0 else None      # the last whole picture
    for c in cuts:
        if end is not None and last >= end:
            break
        c = dict(c)
        n = max(int(round(c["d"] * fps)), last)
        e = int(round(c["f"] * fps))
        if end is not None:
            n, e = min(n, end - 1), min(e, end)
        e = max(e, n + 1)
        c["d"], c["f"] = round(n / fps, 6), round(e / fps, 6)
        c["frames"], c["fps"] = e - n, fps
        half = (c["f"] - c["d"]) / 2.0
        c["fi"], c["fo"] = min(c["fi"], half), min(c["fo"], half)
        out.append(c)
        last = e
    return out


def piece_length(path, fallback=None):
    """The length of an encoded piece as the join will count it (with an ffmpeg fallback when
    ffprobe is absent, as in the Windows and Level-1 macOS bundles)."""
    fp = ffprobe_exe()
    if fp:
        try:
            r = subprocess.run([fp, "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", str(path)],
                               capture_output=True, text=True, timeout=120, **_RUN_FLAGS)
            val = float(r.stdout.strip())
            if val > 0:
                return val
        except (OSError, ValueError, subprocess.TimeoutExpired):
            pass
    ff = ffmpeg_exe()
    if ff:
        try:
            r = subprocess.run([ff, "-nostdin", "-hide_banner", "-i", str(path)],
                               capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=120, **_RUN_FLAGS)
            m = re.search(r"Duration:\s*(\d+):(\d+):(\d+(?:\.\d+)?)", r.stderr or "")
            if m:
                val = int(m.group(1)) * 3600 + int(m.group(2)) * 60 + float(m.group(3))
                if val > 0:
                    return val
        except (OSError, ValueError, subprocess.TimeoutExpired):
            pass
    if fallback is not None and fallback > 0:
        return float(fallback)
    raise RuntimeError(_("This file cannot be read."))


# ------------------------------------------------------------------------------------------
# Producing the edit
# ------------------------------------------------------------------------------------------

class Cancelled(Exception):
    pass


def _run_ffmpeg(cmd, task, log, on_time=None):
    cmd = cmd[:1] + ["-nostdin", "-v", "error", "-progress", "pipe:1", "-nostats"] + cmd[1:]
    with open(log, "w", encoding="utf-8") as err:
        proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=err, text=True, encoding="utf-8", errors="replace", **_popen_group_flags())
    task["proc"] = proc
    try:
        for line in proc.stdout:
            if task.get("cancelled"):
                _kill_proc(proc)
                break
            if on_time and line.startswith("out_time_us="):
                try:
                    on_time(int(line.split("=", 1)[1]) / 1e6)
                except ValueError:
                    pass
        proc.wait()
    finally:
        if proc.stdout:
            proc.stdout.close()
        task["proc"] = None
    if task.get("cancelled"):
        raise Cancelled()
    if proc.returncode != 0:
        try:
            with open(log, encoding="utf-8", errors="replace") as f:
                detail = f.read()[-600:].strip()
        except OSError:
            detail = ""
        raise RuntimeError(detail or "ffmpeg failed")


# The centre of the picture, as a square of its shorter side (even, for yuv420p). iw and ih are
# the size as displayed: ffmpeg turns a phone's picture upright before the filters run.
SQUARE_FILTER = "crop=2*floor(min(iw\\,ih)/2):2*floor(min(iw\\,ih)/2)"

# finaliser.py's nine passes, as the gauge names them
FINISH_STEPS = {1: "Channels", 2: "Hum and rumble", 3: "Analysis", 4: "Background noise", 5: "Levelling",
                6: "Level", 7: "Fades", 8: "Encoding", 9: "Check"}


# finaliser.py's messages the app knows, said in its own words
FINISH_ERRORS = (("ffmpeg introuvable", "ffmpeg and ffprobe were not found on this computer: install ffmpeg."),
                 ("Dépendances manquantes", "some of the toolkit's libraries are missing."),
                 ("pyloudnorm manquant", "some of the toolkit's libraries are missing."),
                 ("muet, ou trop court", "this file is silent, or too short to be analysed."),
                 ("n'a pas d'image", "this file has no picture."))


GPU_LOCK = os.path.expanduser("~/.cache/traduction_gpu.lock")   # traduire.acquire_gpu_lock's file
GPU_FREE_MIB = 6000                                               # traduire.wait_for_vram_release's floor


def take_gpu_lock(task):
    """The toolkit's shared lock on the graphics card (Linux and macOS), so that finaliser.py never
    runs beside a transcription or a dub of the toolkit. Returns the open file (closing it frees
    the lock), or None where there is no such lock."""
    try:
        import fcntl
    except ImportError:
        return None
    try:
        os.makedirs(os.path.dirname(GPU_LOCK), exist_ok=True)
        fh = open(GPU_LOCK, "w")
    except OSError:
        return None
    while True:
        try:
            fcntl.flock(fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
            return fh
        except BlockingIOError:
            task["message"] = _("Waiting for the graphics card (another task of the toolkit is using it)…")
            if task.get("cancelled"):
                fh.close()
                raise Cancelled()
            time.sleep(1.0)
        except OSError:
            fh.close()
            return None


def free_gpu(task, url=OLLAMA_URL, timeout=60.0, wait=True):
    """traduire.free_gpu_for_task: the models Ollama keeps loaded (a translation a few minutes ago
    leaves gemma4:31b in the card for five minutes) are unloaded, then the card's memory is
    awaited, so that DeepFilterNet does not run out of it. wait=False only unloads: before a
    transcription or an export, which run on the processor but must not share the memory of a
    Mac (one memory for everything) with a model nobody is using."""
    unloaded = False
    try:
        for m in (ollama_json(url, "/api/ps", timeout=3) or {}).get("models", []):
            name = m.get("name") or m.get("model")
            if name:
                task["message"] = _("Freeing the graphics card…")
                ollama_json(url, "/api/generate", timeout=30, data={"model": name, "keep_alive": 0})
                unloaded = True
    except Exception:
        pass
    if not wait or not unloaded or not shutil.which("nvidia-smi"):
        return unloaded
    end = time.time() + timeout
    while time.time() < end and not task.get("cancelled"):
        try:
            out = subprocess.run(["nvidia-smi", "--query-gpu=memory.free", "--format=csv,noheader,nounits"],
                                 capture_output=True, text=True, timeout=10, **_RUN_FLAGS).stdout
            if min(int(v) for v in out.split()) >= GPU_FREE_MIB:
                return unloaded
        except Exception:
            return unloaded
        time.sleep(1.0)
    return unloaded


def finish_sound(task, toolkit, src, fmt, channels, folder, share=(0.0, 1.0), python=None, path_first=None):
    """finaliser.py of the toolkit on `src`, written into `folder` as `<stem>_podcast.<fmt>`:
    the sound finished as for a podcast (mains hum, the background when it is a steady noise,
    the level to the norm, constant gain), its length kept to the sample so the log, the edit
    list and the subtitles stay true (--sans-rognage). Returns (path, the JSON report)."""
    script = os.path.join(toolkit, "finaliser.py")
    if not os.path.isfile(script):
        raise RuntimeError(_("finaliser.py is not in the toolkit folder %1.", toolkit))
    src, folder = Path(src), Path(folder)
    cmd = [python or toolkit_python(), script, str(src), "--format", fmt, "--sans-rognage", "--forcer",
           "--canaux", "stereo" if channels >= 2 else "mono", "-o", str(folder)]
    env = dict(os.environ, PYTHONIOENCODING="utf-8", PYTHONUNBUFFERED="1")
    if path_first:
        env["PATH"] = path_first + os.pathsep + env.get("PATH", "")
    lock = take_gpu_lock(task)
    try:
        free_gpu(task)
        proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, encoding="utf-8", errors="replace",
                                env=env, cwd=toolkit, **_popen_group_flags())
    except BaseException:
        if lock:
            lock.close()
        raise
    task["proc"] = proc
    a, b = share
    lines = []
    try:
        for line in proc.stdout:
            if task.get("cancelled"):
                _kill_proc(proc)
                break
            line = line.strip()
            if not line:
                continue
            lines.append(line)
            m = re.match(r"\[(\d)/9\]", line)
            if m:
                k = int(m.group(1))
                task["progress"] = a + (b - a) * (k - 1) / 9.0
                task["message"] = _("Sound: %1", _(FINISH_STEPS.get(k, "")))
        proc.wait()
    finally:
        if proc.stdout:
            proc.stdout.close()
        task["proc"] = None
        if lock:
            lock.close()
    if task.get("cancelled"):
        raise Cancelled()
    done = folder / f"{src.stem}_podcast.{fmt}"
    if proc.returncode != 0 or not done.exists():
        failed = [l.split(":", 1)[1].strip() for l in lines if l.startswith("✗") and ":" in l]
        detail = failed[0] if failed else " · ".join(lines[-6:])
        whole = "\n".join(lines)
        for french, known in FINISH_ERRORS:
            if french in whole:
                detail = _(known)
                break
        raise RuntimeError(_("the sound could not be improved (finaliser.py): %1", detail[-500:]))
    report = read_json(folder / f"{src.stem}_podcast.json", {}) or {}
    task["progress"] = b
    return done, report


def sound_summary(report):
    """What finaliser.py did, in the words of the app, from its JSON report; [] without one."""
    if not report:
        return []
    plan, a, m = report.get("plan") or {}, report.get("analyse") or {}, report.get("mesures") or {}
    L = []
    if a.get("ronflette"):
        L.append(_("mains hum at %1 Hz removed", ", ".join(str(h) for h in a["ronflette"])))
    what = str(m.get("debruitage") or "")
    if plan.get("debruitage") and "DeepFilterNet" in what:
        L.append(_("background noise reduced, by %1 dB at most", plan["debruitage"]))
    elif plan.get("debruitage") and "spectrale" in what:
        L.append(_("background noise reduced gently (the stronger cleaning harmed the voice)"))
    elif plan.get("debruitage"):
        L.append(_("background left as it is: cleaning it harmed the voice"))
    elif a.get("ecart_db") is not None and a["ecart_db"] >= 40:
        L.append(_("background already clean (%1 dB under the voice)", int(round(a["ecart_db"]))))
    elif a.get("part_tonale") is not None and a["part_tonale"] > 0.25:
        L.append(_("background left as it is: music, not noise"))
    elif (a.get("regularite_db") or 0) > 5:
        L.append(_("background left as it is: it changes along the file"))
    if plan.get("nivelage"):
        L.append(_("uneven voice levels evened out, slowly"))
    if m.get("gain_db") is not None:
        final = (m.get("final") or {}).get("lufs")
        line = _("level %1 dB", f"{m['gain_db']:+.1f}") + (f" → {final:.1f} LUFS" if final is not None else "")
        if m.get("limiteur"):
            line += ", " + _("%1 dB taken from the peaks alone", f"{m.get('retire_aux_cretes_db') or 0:.1f}")
        L.append(line)
    d = report.get("dnsmos") or {}
    if (d.get("avant") or {}).get("sig") and (d.get("apres") or {}).get("sig"):
        L.append(_("voice quality %1 → %2 (DNSMOS, out of 5)", d["avant"]["sig"], d["apres"]["sig"]))
    return L


def _make_work_tmp():
    """Scratch folder under DATA_DIR/tmp (outside cloud-synced folders such as kDrive/OneDrive/iCloud)."""
    root = Path(DATA_DIR) / "tmp"
    root.mkdir(parents=True, exist_ok=True)
    now = time.time()
    for stale in root.glob("edit_*"):
        try:
            if stale.is_dir() and now - stale.stat().st_mtime > 24 * 3600:
                shutil.rmtree(stale, ignore_errors=True)
        except OSError:
            pass
    return Path(tempfile.mkdtemp(prefix="edit_", dir=str(root)))


def _atomic_replace(src, dst):
    """Atomic rename with brief retries for transient Windows / cloud-sync file-scanner locks."""
    for attempt in range(6):
        try:
            os.replace(src, dst)
            return
        except PermissionError:
            if attempt == 5:
                raise
            time.sleep(0.25 * (attempt + 1))


def produce_video(task, source, cuts, fade, image_fade, out, burn=None, tracks=(), square=False, finish=None,
                  has_audio=True, audio_channels=2):
    """One intermediate file per piece (x264 CFR picture), then one join: the picture is copied as
    it is, the sound encoded once. Intermediates live in DATA_DIR/tmp and are unlinked as soon as
    consumed so cloud-synced output folders never upload multi-GB scratch files."""
    ff = ffmpeg_exe()
    total = max(0.001, sum(c["f"] - c["d"] for c in cuts))
    tmp = _make_work_tmp()
    if not has_audio:
        finish = None
    share = 0.6 if burn else 0.96
    if finish:
        share *= 0.55
    sub = None
    try:
        decoded = tmp / "original.wav"
        offset = 0.0
        if has_audio:
            task["message"] = _("Reading the sound")
            decode_sound(task, source, decoded, 48000, min(2, max(1, int(audio_channels or 2))))
            offset = audio_offset(source)
        done, pieces = 0.0, []
        for k, c in enumerate(cuts):
            dur = c["f"] - c["d"]
            task["message"] = _("Piece %1 of %2", k + 1, len(cuts))
            vf = [f"fps={c['fps']:.6f}"] if c.get("frames") else []
            if square:
                vf.append(SQUARE_FILTER)
            if image_fade and fade > 0:
                fv = min(fade, dur / 2.0)
                if c.get("vi", True):
                    vf.append(f"fade=t=in:st=0:d={fv:.3f}")
                if c.get("vo", True):
                    vf.append(f"fade=t=out:st={dur - fv:.3f}:d={fv:.3f}")
            piece = tmp / f"piece_{k:04d}.mkv"
            if c.get("frames"):
                # a whole number of CFR pictures from the one at d + offset (sought a quarter of a picture before it)
                ss = max(0.0, c["d"] + offset - 0.25 / c["fps"])
                cmd = [ff, "-y", "-ss", f"{ss:.6f}", "-i", source,
                       "-frames:v", str(c["frames"]), "-map", "0:v:0", "-an"]
            else:
                ss = max(0.0, c["d"] + offset)
                cmd = [ff, "-y", "-ss", f"{ss:.3f}", "-i", source, "-t", f"{dur:.3f}", "-map", "0:v:0", "-an"]
            if vf:
                cmd += ["-vf", ",".join(vf)]
            cmd += ["-c:v", "libx264", "-crf", "18", "-preset", "medium", "-pix_fmt", "yuv420p", str(piece)]
            base = done

            def advance(t, base=base, dur=dur):
                task["progress"] = share * (base + min(t, dur)) / total

            _run_ffmpeg(cmd, task, str(tmp / "ffmpeg.log"), advance)
            pieces.append(piece)
            done += dur
        # the sound of each piece lasts exactly as long as its pictures: the join stays in sync
        task["message"] = _("Joining")
        sound = tmp / "edit.wav"
        if has_audio:
            lengths = [piece_length(p, fallback=cuts[idx]["f"] - cuts[idx]["d"]) for idx, p in enumerate(pieces)]
            # original.wav and audio16k.wav both start at audio packet 0, so edit_sound uses offset=0.0
            edit_sound(task, decoded, cuts, lengths, sound, 0.0, share=(share * 0.97, share))
            decoded.unlink()
        lst = tmp / "list.txt"
        with open(lst, "w", encoding="utf-8") as f:
            for p in pieces:
                f.write("file '" + str(p).replace("'", "'\\''") + "'\n")
        partial = out.with_name(out.stem + ".partial" + out.suffix)
        joined = tmp / "joined.mov" if finish else partial
        cmd = [ff, "-y", "-f", "concat", "-safe", "0", "-i", str(lst)]
        if has_audio:
            cmd += ["-i", str(sound)]
        first_sub_idx = 2 if has_audio else 1
        if not finish:
            for _lang, srt in tracks:
                cmd += ["-i", str(srt)]
        cmd += ["-map", "0:v:0"]
        if has_audio:
            cmd += ["-map", "1:a:0"]
        if not finish:
            for k in range(len(tracks)):
                cmd += ["-map", f"{k + first_sub_idx}:0"]
        if burn:
            sub = tmp / ("subs" + Path(burn[0]).suffix.lower())
            shutil.copy2(burn[0], sub)
            vf = f"subtitles='{filter_path(sub)}'"
            if burn[1]:
                vf += f":force_style='{burn[1]}'"
            fonts = bundled_fonts_dir()
            if fonts:
                vf += f":fontsdir='{filter_path(fonts)}'"
            cmd += ["-vf", vf, "-c:v", "libx264", "-crf", "18", "-preset", "medium", "-pix_fmt", "yuv420p"]
        else:
            cmd += ["-c:v", "copy"]
        if finish:
            cmd += ["-c:a", "pcm_s16le", str(joined)]
        else:
            if has_audio:
                cmd += ["-c:a", "aac", "-b:a", "192k"]
            if tracks:
                cmd += ["-c:s", "mov_text"]
                for k, (lang, _srt) in enumerate(tracks):
                    cmd += [f"-metadata:s:s:{k}", "language=" + ISO3.get(lang, "und")]
            cmd += ["-movflags", "+faststart", str(partial)]
        join_end = share + (1.0 - share) * (0.3 if finish else 1.0)
        try:
            _run_ffmpeg(cmd, task, str(tmp / "ffmpeg.log"), lambda t: task.update(progress=share + (join_end - share) * min(t / total, 1.0)))
            for p in pieces:
                try:
                    p.unlink()
                except OSError:
                    pass
            if sound.exists():
                try:
                    sound.unlink()
                except OSError:
                    pass
            if finish:
                finished, report = finish_sound(task, finish["toolkit"], joined, "mp4", finish["channels"], tmp, share=(join_end, 0.98),
                                                python=finish.get("python"), path_first=finish.get("path_first"))
                try:
                    joined.unlink()
                except OSError:
                    pass
                task["sound"] = report
                task["message"] = _("Joining")
                cmd = [ff, "-y", "-i", str(finished)]
                for _lang, srt in tracks:
                    cmd += ["-i", str(srt)]
                cmd += ["-map", "0:v:0", "-map", "0:a:0"]
                for k in range(len(tracks)):
                    cmd += ["-map", f"{k + 1}:0"]
                cmd += ["-c:v", "copy", "-c:a", "copy"]
                if tracks:
                    cmd += ["-c:s", "mov_text"]
                    for k, (lang, _srt) in enumerate(tracks):
                        cmd += [f"-metadata:s:s:{k}", "language=" + ISO3.get(lang, "und")]
                cmd += ["-movflags", "+faststart", str(partial)]
                _run_ffmpeg(cmd, task, str(tmp / "ffmpeg.log"))
            _atomic_replace(partial, out)
        finally:
            if partial.exists():
                try:
                    partial.unlink()
                except OSError:
                    pass
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def produce_audio(task, source, cuts, audio, fmt, out, finish=None):
    """The sound is decoded once, the edit made from it to the sample (see edit_sound, RF64 float),
    then encoded — or handed directly to finaliser.py without a redundant 4 GB-limited WAV copy."""
    ff = ffmpeg_exe()
    audio = audio or {}
    codec = {"mp3": ["-c:a", "libmp3lame", "-b:a", "192k"], "m4a": ["-c:a", "aac", "-b:a", "192k", "-movflags", "+faststart"],
             "wav": ["-c:a", "pcm_s16le", "-rf64", "auto"]}[fmt]
    partial = out.with_name(out.stem + ".partial" + out.suffix)
    tmp = _make_work_tmp()
    taking = 0.55 if finish else 0.97
    try:
        task["message"] = _("Reading the sound")
        decoded = tmp / "original.wav"
        decode_sound(task, source, decoded, audio.get("rate") or None, audio.get("channels") or None)
        task["message"] = _("Taking the passages")
        sound = tmp / "edit.wav"
        edit_sound(task, decoded, cuts, [c["f"] - c["d"] for c in cuts], sound, 0.0, share=(0.05, taking))
        decoded.unlink()
        task["message"] = _("Encoding")
        if finish:
            finished, report = finish_sound(task, finish["toolkit"], sound, fmt, finish["channels"], tmp, share=(taking, 0.99),
                                            python=finish.get("python"), path_first=finish.get("path_first"))
            try:
                sound.unlink()
            except OSError:
                pass
            task["sound"] = report
            _atomic_replace(finished, partial)
        else:
            _run_ffmpeg([ff, "-y", "-i", str(sound)] + codec + [str(partial)], task, str(tmp / "ffmpeg.log"))
        _atomic_replace(partial, out)
    finally:
        if partial.exists():
            try:
                partial.unlink()
            except OSError:
                pass
        shutil.rmtree(tmp, ignore_errors=True)


# ------------------------------------------------------------------------------------------
# The log of the cuts and the edit list (CMX 3600)
# ------------------------------------------------------------------------------------------

def hmsm(t):
    ms = int(round(max(0.0, t) * 1000))
    h, r = divmod(ms, 3600000)
    m, r = divmod(r, 60000)
    s, ms = divmod(r, 1000)
    return f"{h:02d}:{m:02d}:{s:02d}.{ms:03d}"


def stamp(t):
    """A time in the margin of the page and in the list of passages: 05:05, and 1:05:05 past
    the hour (the hours were cut off until 1.6.1)."""
    t = max(0, int(round(t)))
    h, r = divmod(t, 3600)
    m, s = divmod(r, 60)
    return f"{h}:{m:02d}:{s:02d}" if h else f"{m:02d}:{s:02d}"


def plain(t):
    """A duration for a human: 1:02:03 or 2:03."""
    t = max(0, int(round(t)))
    h, r = divmod(t, 3600)
    m, s = divmod(r, 60)
    return f"{h}:{m:02d}:{s:02d}" if h else f"{m}:{s:02d}"


def _secs(t, digits=3):
    return f"{t:.{digits}f} " + _("s")


def _text_of(tokens, a, b):
    return " ".join(t[0] if t[0] is not None else _("[%1 without words]", _secs(t[2] - t[1], 1)) for t in tokens[max(0, a):b + 1])


def _para(text, indent):
    return textwrap.wrap(text, width=72, initial_indent=indent, subsequent_indent=indent) or [indent + _("(without words)")]


def log_text(out, project, tokens, cuts, mode, fade, image_fade, fmt, square=False, sound=None, subtitles=None, aligned=None):
    duration = project.get("duration") or 0.0
    kept = sum(c["f"] - c["d"] for c in cuts)
    video = fmt == "mp4"
    title = _("LOG OF THE CUTS")
    L = [title, "=" * len(title), "",
         f"{_('Original file'):<18}: {project['source']}",
         f"{'':<18}  " + _("duration %1", hmsm(duration)),
         f"{_('Edit produced'):<18}: {out}",
         f"{'':<18}  " + _("duration %1, on %2", hmsm(kept), time.strftime("%Y-%m-%d %H:%M")),
         f"{_('Setting'):<18}: " + (_("the marked text is removed, all the rest is kept") if mode == "cut" else _("the marked text is kept")),
         f"{_('Fade asked'):<18}: {_secs(SOUND_FADE, 2)} " + _("(the sound fade never bites a word: it is shorter when the cut is tight)")]
    if aligned is not None:
        L.append(f"{_('Cuts'):<18}: " + (_("%1 placed between the words as the sound says them", aligned) if aligned
                                         else _("on the word times of the transcription")))
    if video:
        L.append(f"{_('Picture'):<18}: " + (_("straight cuts") if not (image_fade and fade > 0)
                                           else _("fade to black between two kept passages (%1), straight cut where something is removed", _secs(fade, 1))))
        if square:
            L.append(f"{_('Frame'):<18}: " + _("square (1:1), the centre of the picture"))
        if subtitles:
            L.append(f"{_('Subtitles'):<18}: {subtitles}")
    if sound:
        lines = sound_summary(sound) or [_("finished by finaliser.py")]
        L.append(f"{_('Sound'):<18}: " + "; ".join(lines))
        for alert in sound.get("alertes") or []:
            L.append(f"{'':<18}  ⚠ {alert}")
    L += [f"{_('Pieces kept'):<18}: {len(cuts)}", f"{_('Removed in all'):<18}: {hmsm(max(0.0, duration - kept))}", "",
          _("Times are hours:minutes:seconds.thousandths."), ""]

    def removed(start, end, a, b):
        if end - start < 0.05:
            return
        L.append(f"  {_('REMOVED')}  {hmsm(start)} → {hmsm(end)}   ({_secs(end - start)})")
        L.extend(_para(_text_of(tokens, a, b), "    ") if a <= b else ["    " + _("(without words)")])
        L.append("")

    n = len(tokens)
    removed(0.0, cuts[0]["d"], 0, cuts[0]["range"][0] - 1)
    position = 0.0
    for k, c in enumerate(cuts):
        dur = c["f"] - c["d"]
        L.append("-" * 72)
        L.append(_("PIECE %1", k + 1))
        L.append(f"  {_('in the original'):<16} {hmsm(c['d'])} → {hmsm(c['f'])}   ({_secs(dur)})")
        L.append(f"  {_('in the edit'):<16} {hmsm(position)} → {hmsm(position + dur)}")
        L.append(f"  {_('sound'):<16} " + _("fade in %1, fade out %2", _secs(c["fi"]), _secs(c["fo"])))
        if video:
            if image_fade and fade > 0:
                L.append(f"  {_('Picture').lower():<16} " + (_("fade in") if c.get("vi", True) else _("straight in")) + ", "
                         + (_("fade out to black") if c.get("vo", True) else _("straight out")))
            else:
                L.append(f"  {_('Picture').lower():<16} " + _("straight in and out"))
        L.append("  " + _("text"))
        L.extend(_para(_text_of(tokens, c["range"][0], c["range"][1]), "    "))
        L.append("")
        position += dur
        if k + 1 < len(cuts):
            removed(c["f"], cuts[k + 1]["d"], c["range"][1] + 1, cuts[k + 1]["range"][0] - 1)
    removed(cuts[-1]["f"], duration, cuts[-1]["range"][1] + 1, n - 1)
    return "\n".join(L) + "\n"


def _timecode(frames, base, drop):
    if drop:
        d = 2 if base == 30 else 4
        per_ten, per_minute = base * 600 - d * 9, base * 60 - d
        tens, rest = divmod(frames, per_ten)
        frames += d * 9 * tens
        if rest >= d:
            frames += d * ((rest - d) // per_minute)
    ff = frames % base
    ss = (frames // base) % 60
    mm = (frames // (base * 60)) % 60
    hh = (frames // (base * 3600)) % 24
    return f"{hh:02d}:{mm:02d}:{ss:02d}{';' if drop else ':'}{ff:02d}"


def log_edl(out, project, cuts, fmt):
    """CMX 3600 edit list, straight cuts only; the fades are comments."""
    fps = ((project.get("video") or {}).get("fps") or 0.0) if project["type"] == "video" else 0.0
    if not 1.0 <= fps <= 120.0:
        fps = 25.0
    base = int(round(fps))
    drop = abs(fps - 29.97) < 0.01 or abs(fps - 59.94) < 0.01
    channels = (project.get("audio") or {}).get("channels", 2)
    track = ("AA/V" if channels >= 2 else "B") if fmt == "mp4" else ("AA" if channels >= 2 else "A")
    title = re.sub(r"[^A-Za-z0-9 _.-]+", "_", out.stem)[:60]
    L = [f"TITLE: {title}", "FCM: " + ("DROP FRAME" if drop else "NON-DROP FRAME"), ""]
    notes = [f"* READERS VIDEO EDITOR - {time.strftime('%Y-%m-%d %H:%M')}",
             f"* FRAME RATE : {fps:g} FPS, CODES COUNTED IN BASE {base}" + ("" if project["type"] == "video" else " (SOUND ONLY: A CONVENTION)"),
             "* SOURCE STARTS AT 00:00:00:00", "* THE EDIT STARTS AT 01:00:00:00",
             "* STRAIGHT CUTS ONLY : THE FADES ARE GIVEN AS COMMENTS"]
    width = max(3, len(str(len(cuts))))
    position = base * 3600
    for k, c in enumerate(cuts):
        start = int(round(c["d"] * fps))
        end = max(start + 1, int(round(c["f"] * fps)))
        n = end - start
        L.append(f"{k + 1:0{width}d}  {'AX':<8} {track:<5} C        {_timecode(start, base, drop)} {_timecode(end, base, drop)} "
                 f"{_timecode(position, base, drop)} {_timecode(position + n, base, drop)}")
        L.append(f"* FROM CLIP NAME: {Path(project['source']).name}")
        L.append(f"* SOURCE FILE: {project['source']}")
        L.append(f"* AUDIO FADE : IN {c['fi']:.3f} S, OUT {c['fo']:.3f} S")
        if fmt == "mp4":
            L.append("* PICTURE : IN " + ("FADE" if c.get("vi", True) else "STRAIGHT") + ", OUT " + ("FADE TO BLACK" if c.get("vo", True) else "STRAIGHT"))
        L.append("")
        position += n
    return "\n".join(L + notes) + "\n"


def write_logs(out, project, tokens, cuts, mode, fade, image_fade, fmt, square=False, sound=None, subtitles=None, aligned=None):
    image = image_fade and fade > 0
    cuts_edl = cuts if image else [dict(c, vi=False, vo=False) for c in cuts]
    written = []
    for ext, content in (("txt", log_text(out, project, tokens, cuts, mode, fade, image_fade, fmt, square, sound, subtitles, aligned)),
                         ("edl", log_edl(out, project, cuts_edl, fmt))):
        path = out.with_suffix("." + ext)
        with open(path, "w", encoding="utf-8") as f:
            f.write(content)
        written.append(str(path))
    return written


# ------------------------------------------------------------------------------------------
# Projects on disk: one folder per source file (sound, text, highlighting)
# ------------------------------------------------------------------------------------------

def read_json(path, default=None):
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return default


def write_json(path, data):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f"{path.name}.{os.getpid()}.{threading.get_ident()}.tmp")
    try:
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False)
        _atomic_replace(tmp, path)
    finally:
        if tmp.exists():
            try:
                tmp.unlink()
            except OSError:
                pass


def project_dir(source):
    st = os.stat(source)
    key = f"{os.path.abspath(source)}|{st.st_size}|{int(st.st_mtime)}"
    pid = hashlib.sha1(key.encode("utf-8")).hexdigest()[:10]
    slug = (re.sub(r"[^\w.-]+", "_", Path(source).stem).strip("_.") or "file")[:60]
    d = Path(PROJECTS_DIR) / f"{slug}-{pid}"
    d.mkdir(parents=True, exist_ok=True)
    return d


def ranges_from_times(tokens, times):
    chosen = []
    for i, t in enumerate(tokens):
        mid = (t[1] + t[2]) / 2.0
        if any(a <= mid <= b for a, b in times):
            chosen.append([i, i])
    return [list(p) for p in clean_ranges(chosen, len(tokens))]


# ------------------------------------------------------------------------------------------
# Passages that look like ads: proposed as cuts, never cut until the user says so
# ------------------------------------------------------------------------------------------

SPONSORBLOCK_API = "https://sponsor.ajay.app/api/skipSegments/"
SPONSORBLOCK_CATEGORIES = ("sponsor", "selfpromo", "interaction")
_YOUTUBE_ID = re.compile(r"^[A-Za-z0-9_-]{11}$")


def youtube_id(url):
    """The video id of a YouTube address (watch, youtu.be, shorts, live, embed), or ''."""
    from urllib.parse import urlparse, parse_qs
    try:
        u = urlparse((url or "").strip())
    except ValueError:
        return ""
    host = (u.hostname or "").lower()
    if host.startswith("www.") or host.startswith("m."):
        host = host.split(".", 1)[1]
    vid = ""
    if host == "youtu.be":
        vid = u.path.strip("/").split("/")[0]
    elif host in ("youtube.com", "music.youtube.com", "youtube-nocookie.com"):
        if u.path == "/watch":
            vid = (parse_qs(u.query).get("v") or [""])[0]
        else:
            parts = u.path.strip("/").split("/")
            if len(parts) >= 2 and parts[0] in ("shorts", "live", "embed", "v"):
                vid = parts[1]
    return vid if _YOUTUBE_ID.match(vid or "") else ""


def sponsorblock_url(video_id):
    """The question asked: only the first 4 hex digits of the SHA-256 of the id leave the computer."""
    from urllib.parse import quote
    prefix = hashlib.sha256(video_id.encode("utf-8")).hexdigest()[:4]
    cats = json.dumps(list(SPONSORBLOCK_CATEGORIES), separators=(",", ":"))
    return SPONSORBLOCK_API + prefix + "?categories=" + quote(cats, safe="")


def sponsorblock_segments(answer, video_id):
    """The passages to skip for this video in SponsorBlock's answer (every video sharing the prefix)."""
    out = []
    for video in answer if isinstance(answer, list) else []:
        if not isinstance(video, dict) or video.get("videoID") != video_id:
            continue
        for s in video.get("segments") or []:
            try:
                if s.get("actionType", "skip") != "skip" or s.get("category") not in SPONSORBLOCK_CATEGORIES:
                    continue
                a, b = float(s["segment"][0]), float(s["segment"][1])
            except (AttributeError, KeyError, IndexError, TypeError, ValueError):
                continue
            if b - a >= 0.5:
                out.append({"start": round(a, 3), "end": round(b, 3), "category": s["category"]})
    return sorted(out, key=lambda s: s["start"])


def fetch_sponsorblock(video_id, timeout=10):
    """The skip passages SponsorBlock knows for this video: [] when none, None when it could not be asked."""
    import urllib.request
    import urllib.error
    req = urllib.request.Request(sponsorblock_url(video_id), headers={"User-Agent": APP + "/" + VERSION})
    try:
        with https_open(req, timeout) as r:
            return sponsorblock_segments(json.loads(r.read().decode("utf-8")), video_id)
    except urllib.error.HTTPError as ex:
        return [] if ex.code == 404 else None
    except Exception:            # noqa: BLE001 — no network, a slow server: no proposal, no message
        return None


def starts_paragraph(gap, new_sentence, chars):
    """The Reader's paragraph rule: a pause of 2 s, of 0.9 s after a sentence, or 0.25 s once 900 characters are written."""
    return gap >= 2.0 or (new_sentence and gap >= 0.9) or (new_sentence and chars >= 900 and gap >= 0.25)


def paragraph_spans(tokens):
    """The paragraphs of the page as (first, last) token indices; a passage without words ends one."""
    spans, a, chars, prev_sentence, prev_end = [], -1, 0, None, 0.0
    for i, (t, d, f, s) in enumerate(tokens):
        if t is None:
            if a >= 0:
                spans.append((a, i - 1))
            a = -1
            continue
        if a < 0:
            a, chars = i, 0
        elif starts_paragraph(d - prev_end, s != prev_sentence, chars):
            spans.append((a, i - 1))
            a, chars = i, 0
        chars += len(t) + 1
        prev_sentence, prev_end = s, f
    if a >= 0:
        spans.append((a, len(tokens) - 1))
    return spans


# What marks an ad in what is said. One STRONG phrase is enough for its paragraph; WEAK phrases
# only count two different ones together. EXCEPTIONS are blanked out first (a bill "sponsored by"
# a senator is news, not an ad). The text is lowercased, ’ → ', ё → е, spaces collapsed.
AD_STRONG = {
    "en": [r"\bsponsored by\b",
           r"\btoday'?s sponsor\b",
           r"\bour sponsor (today|for (this|today'?s) (video|episode|show))\b",
           r"\b(this|the) (video|episode|podcast|show)'?s sponsor\b",
           r"\bsponsor of (this|today'?s) (video|episode|show|podcast)\b",
           r"\bfor sponsoring (this|today'?s|the) (video|episode|show|podcast)\b",
           r"\bbrought to you by\b",
           r"\b(promo|discount|coupon) code\b",
           r"\b(use|enter) (my |the )?code [\w-]+ (at checkout|for \d|to get \d)"],
    "fr": [r"\bsponsoris[ée]e?s? par\b",
           r"\bcode (promo|promotionnel|de r[ée]duction|r[ée]duc)\b",
           r"\bpartenaire (de cette vid[ée]o|de cet [ée]pisode|du jour|de la vid[ée]o|de l'[ée]pisode)\b",
           r"\bvous est offerte? par\b"],
    "de": [r"\bgesponsert (von|durch)\b",
           r"\b(video|folge|episode|podcast|stream) (wird|ist|wurde) (heute )?(von ([\w-]+ ){1,4})?gesponsert\b",
           r"\b(rabatt|gutschein|promo|aktions)-?code\b",
           r"\b(heutiger|heutigen|heutige) sponsor\b",
           r"\bsponsor (dieses|des heutigen) (videos?|folge|episode)\b",
           r"\b(enthält|beinhaltet) (bezahlte )?werbung\b"],
    "es": [r"\bpatrocinad[oa]s? por\b",
           r"\bc[óo]digo (de descuento|promocional|promo)\b",
           r"\bnuestro patrocinador\b",
           r"\bpatrocinador (de hoy|del d[íi]a|de este (v[íi]deo|episodio|programa))\b",
           r"\bpor patrocinar (este|el) (v[íi]deo|episodio|programa)\b"],
    "pt": [r"\bpatrocinad[oa]s? (por|pel[oa])\b",
           r"\bc[óo]digo (de desconto|promocional|promo)\b",
           r"\bcupom de desconto\b",
           r"\bnosso patrocinador\b",
           r"\bpatrocinador (de hoje|do dia|deste (v[íi]deo|epis[óo]dio|programa))\b"],
    "ru": [r"\bпромокод\w*",
           r"\bспонсор(ом)? (этого|сегодняшнего|нашего) (видео|выпуска|ролика|подкаста)\b",
           r"\b(видео|выпуск|ролик|подкаст)\w* спонсиру\w*",
           r"\bрекламн\w+ интеграци\w*",
           r"\bпартнер\w* (этого|сегодняшнего) (видео|выпуска|ролика)\b"],
}
AD_WEAK = {
    "en": [r"\blinks? (is |are )?(in the (description|show notes)|below)\b",
           r"\b\d+ ?(%|percent|per cent) off\b(?!-)",
           r"\bat checkout\b",
           r"\bfree trial\b",
           r"\buse (my |the )?code\b",
           r"\b(go|head over|head) to [\w-]+ ?(\.|dot) ?(com|io|co|net|org)\b",
           r"\bexclusive (offer|deal|discount)\b"],
    "fr": [r"\bnotre partenaire\b",
           r"\ben partenariat avec\b",
           r"\blien (en|dans la|dans ma) (description|bio)\b",
           r"\bparrain[ée]e?s? par\b",
           r"\b\d+ ?(%|pour ?cent) de (r[ée]duction|remise)\b",
           r"\boffre (exclusive|sp[ée]ciale)\b",
           r"\bavec le code\b"],
    "de": [r"\bunser(em|en)? sponsor\b",
           r"\blinks? in der (video)?beschreibung\b",
           r"\b\d+ ?(%|prozent) rabatt\b",
           r"\bin kooperation mit\b",
           r"\bmit dem code\b",
           r"\bexklusives? angebot\b"],
    "es": [r"\benlaces? (en|de) la descripci[óo]n\b",
           r"\b\d+ ?(%|por ?ciento) de descuento\b",
           r"\bcup[óo]n\b",
           r"\ben colaboraci[óo]n con\b",
           r"\bcon el c[óo]digo\b",
           r"\boferta exclusiva\b"],
    "pt": [r"\blinks? na descri[çc][ãa]o\b",
           r"\b\d+ ?(%|por ?cento) de desconto\b",
           r"\bcupom\b",
           r"\bem parceria com\b",
           r"\bcom o c[óo]digo\b"],
    "ru": [r"\bспонсор\w*",
           r"\b(по )?ссылк\w* (в|под) (описании|видео)\b|\bпо ссылке\b",
           r"\bскидк\w* (в |до )?\d+ ?(%|процент\w*)|\b\d+ ?(%|процент\w*) скидк\w*"],
}
AD_EXCEPTIONS = [
    r"\b(bill|legislation|resolution|amendment|act|measure|law|proposal|study|research|trial|survey|conference|summit|event"
    r"|tournament|race|team|program|programme)s? (that |which )?(was |is |were |are |being |been |has been )?(co-?)?sponsored by\b",
    r"\b(projet|proposition|loi|texte|tournoi|[ée]v[ée]nement|[ée]tude|[ée]quipe|course|colloque|conf[ée]rence|programme)s? "
    r"(de loi )?(\w+ ){0,3}(sponsoris|parrain)[ée]e?s? par\b",
    r"\b(gesetz|gesetzentwurf|turnier|studie|veranstaltung|konferenz|team|mannschaft|projekt|programm)\w* (wird |wurde |ist )?"
    r"(\w+ ){0,3}gesponsert (von|durch)\b",
    r"\b(ley|proyecto|torneo|evento|estudio|equipo|congreso|conferencia|programa|campeonato|lei|projeto|torneio|estudo|equipe"
    r"|time|congresso|confer[êe]ncia)s? (de (ley|lei) )?(\w+ ){0,3}patrocinad[oa]s? (por|pel[oa])\b",
]
_AD_STRONG = [re.compile(p) for ps in AD_STRONG.values() for p in ps]
_AD_WEAK = [re.compile(p) for ps in AD_WEAK.values() for p in ps]
_AD_EXCEPTIONS = [re.compile(p) for p in AD_EXCEPTIONS]


def ad_text(text):
    t = (text or "").lower().replace("’", "'").replace("‘", "'").replace("ʼ", "'").replace("ё", "е")
    t = re.sub(r"\s+", " ", t.replace(" ", " ").replace(" ", " "))
    for ex in _AD_EXCEPTIONS:
        t = ex.sub(lambda m: " " * len(m.group(0)), t)
    return t


def looks_like_ad(text):
    """One strong phrase, or two different weak ones."""
    t = ad_text(text)
    if any(p.search(t) for p in _AD_STRONG):
        return True
    return sum(1 for p in _AD_WEAK if p.search(t)) >= 2


def ad_passages(tokens):
    """The paragraphs whose words look like an ad, as (first, last) tokens; neighbouring ones are one passage
    (with the passage without words between them)."""
    out = []
    for a, b in paragraph_spans(tokens):
        if not looks_like_ad(" ".join(tokens[i][0] for i in range(a, b + 1) if tokens[i][0] is not None)):
            continue
        if out and all(tokens[i][0] is None for i in range(out[-1][1] + 1, a)):
            out[-1] = (out[-1][0], b)
        else:
            out.append((a, b))
    return out


def ad_key(source, start, end):
    return f"{source}:{start:.1f}-{end:.1f}"


def ad_proposals(sponsorblock, text_times, dismissed=()):
    """The passages to propose, by time: SponsorBlock's, then the text's that overlap none of them.
    Each: {key, start, end, source ('sponsorblock' or 'text'), category}. Dismissed keys are left out."""
    items = [{"key": ad_key("sb", s["start"], s["end"]), "start": s["start"], "end": s["end"],
              "source": "sponsorblock", "category": s.get("category", "sponsor")} for s in sponsorblock or []]
    for a, b in text_times or []:
        if not any(a < s["end"] and s["start"] < b for s in sponsorblock or []):
            items.append({"key": ad_key("tx", a, b), "start": a, "end": b, "source": "text", "category": "sponsor"})
    gone = set(dismissed or ())
    return sorted((x for x in items if x["key"] not in gone), key=lambda x: x["start"])


def ad_ranges(tokens, items):
    """Each proposal on the tokens of the page: (item, first, last), the tokens whose middle falls inside it."""
    import bisect
    mids = [(t[1] + t[2]) / 2.0 for t in tokens]
    out = []
    for x in items:
        a = bisect.bisect_left(mids, x["start"])
        b = bisect.bisect_right(mids, x["end"]) - 1
        if a <= b:
            out.append((x, a, b))
    return out


# The page's marks, one per token: 0 = nothing, 1 = highlighted (kept in the keep mode, struck in the
# cut mode), STRUCK = struck out inside what is kept (the keep mode only: highlighted, then taken out
# with the other pen, so it stays visible in its passage).
STRUCK = 2


def is_cut(sel, mode, a, b):
    """True when [a, b] is already out of the edit: struck in the cut mode, not highlighted in the keep mode
    (once something is highlighted)."""
    part = sel[a:b + 1]
    if mode == "cut":
        return bool((part == 1).all())
    return bool((sel == 1).any()) and not (part == 1).any()


def with_cuts(sel, mode, ranges):
    """The highlighting once the passages are cut, as an ordinary cut would leave it. In the keep mode with
    nothing highlighted yet, everything else is kept; what is cut inside a kept passage is struck out there."""
    out = sel.copy()
    if mode == "cut":
        for a, b in ranges:
            out[a:b + 1] = 1
    else:
        if not (out == 1).any():
            out[:] = 1
        for a, b in ranges:
            part = out[a:b + 1]
            part[part == 1] = STRUCK
    return out


# ------------------------------------------------------------------------------------------
# Settings, look
# ------------------------------------------------------------------------------------------

def load_config():
    cfg = read_json(CONFIG_FILE, {}) or {}
    cfg.setdefault("page_pt", 14)
    cfg.setdefault("model", MODEL_DEFAULT)
    # the spoken language is found by listening for every new file: the one used last time is
    # not kept (a French talk after an English one came back as a translation)
    cfg.pop("language", None)
    cfg.pop("fade", None)
    cfg.pop("image_fade", None)
    # the translation: Claude Code on the person's own plan (the recommended way), Claude with an
    # API key, or a local model (Ollama). Before 1.16 the default was Ollama: a choice never made
    # by hand goes to Claude, unless Ollama is on this computer.
    cfg.setdefault("llm", "claude_code")
    if cfg["llm"] == "local" and not cfg.get("llm_chosen") and not ollama_installed_quick():
        cfg["llm"] = "claude_code"
    cfg.setdefault("ollama_model", LLM_LOCAL_MODEL)
    cfg.setdefault("review", True)
    cfg.setdefault("target_lang", "fr")
    cfg.setdefault("burn", "none")             # subtitles drawn into the picture of the edit: "none", "src" or a language
    cfg.setdefault("srt_files", False)
    cfg.setdefault("caption_style", "subtitles")  # what is drawn into the picture: "subtitles" (two lines at the bottom) or "captions" (Instagram-like)
    cfg.setdefault("frame", "as_is")           # the picture of the edit: as it is, or a centred square (1:1)
    cfg.setdefault("sound", "as_is")           # the sound of the edit: as it is, or finished by the toolkit (finaliser.py)
    cfg.setdefault("toolkit_dir", "")
    cfg.setdefault("sponsorblock", True)       # YouTube downloads: SponsorBlock asked for the passages that are ads
    return cfg


def save_config(cfg):
    write_json(CONFIG_FILE, cfg)


SANS_FAMILY = "sans-serif"   # "Roboto" once the bundled font is loaded


def bundled_fonts_dir():
    here = os.path.dirname(os.path.abspath(__file__))
    for d in (os.path.join(getattr(sys, "_MEIPASS", ""), "fonts"), os.path.join(here, "fonts"), os.path.join(here, "packaging", "fonts")):
        if d and os.path.isdir(d):
            return d
    return None


def load_bundled_fonts():
    global SANS_FAMILY
    d = bundled_fonts_dir()
    if not d:
        return 0
    n = 0
    for name in sorted(os.listdir(d)):
        if name.lower().endswith((".ttf", ".otf")) and QtGui.QFontDatabase.addApplicationFont(os.path.join(d, name)) >= 0:
            n += 1
    if n:
        SANS_FAMILY = "Roboto"
    return n       # Literata (the serif of Reader's Books) comes from the same folder


def _icon():
    here = getattr(sys, "_MEIPASS", os.path.dirname(os.path.abspath(__file__)))
    for name in (APP + ".png", os.path.join("packaging", APP + ".png")):
        path = os.path.join(here, name)
        if os.path.exists(path):
            return QtGui.QIcon(path)
    return QtGui.QIcon()


def rgba(hex_colour, alpha):
    h = hex_colour.lstrip("#")
    r, g, b = int(h[0:2], 16), int(h[2:4], 16), int(h[4:6], 16)
    return f"rgba({r},{g},{b},{alpha})"


# The colours of the original stabilo page (monter.py in the traduction toolkit): a dark
# chrome around a paper page, a yellow highlighter, pink strike-through in the cut mode.
C_BG, C_PANEL, C_PANEL2, C_BORDER = "#14161a", "#1c1f26", "#0c0e12", "#2a2e38"
C_TEXT, C_MUTED, C_ACCENT, C_ACCENT_H = "#e6e8ec", "#8a90a0", "#ff8a3d", "#ffa362"
C_OK, C_DANGER, C_DANGER_T = "#4ad27e", "#e04b4b", "#ff9d9d"
PAPER, INK, INK2, RULE = "#f6f2e8", "#23211d", "#8b8578", "#e2dccd"
STABILO, STABILO_PRE, GOMME = "#ffe84a", "#fff3a0", "#e9e4d8"
RAYE, RAYE_PRE, RAYE_INK = "#ffc9c2", "#ffe1dc", "#8f3a31"
CURRENT = "#e0621a"
AD_TINT, AD_LINE, AD_BAR = "#dfe5f3", "#3f5fb8", "#e8ecf6"   # a passage proposed as a cut: tinted, a dotted line under it
PAUSE_BG = "#eee8d8"
SERIF_CANDIDATES = ["Literata", "Iowan Old Style", "Palatino Linotype", "Palatino", "Book Antiqua", "Georgia", "Noto Serif",
                    "DejaVu Serif", "Liberation Serif", "FreeSerif"]
MONO_CANDIDATES = ["Menlo", "SF Mono", "Consolas", "DejaVu Sans Mono", "Liberation Mono", "Noto Sans Mono", "Courier New"]
GUTTER = 64                  # the time column in front of each paragraph, in pixels


def pick_font(candidates, fallback):
    families = set(QtGui.QFontDatabase().families())
    return next((f for f in candidates if f in families), fallback)


# ------------------------------------------------------------------------------------------
# The page of text: tokens one after the other, highlighted with the mouse
# ------------------------------------------------------------------------------------------

class Page(QtWidgets.QTextEdit):
    """Read-only text whose words are the tokens. A drag highlights (or erases), a click plays
    from the word, a double click takes the sentence, Shift+click extends from the last word."""
    changed = QtCore.pyqtSignal()
    seek = QtCore.pyqtSignal(float)

    def __init__(self, main):
        super().__init__()
        self.main = main
        self.setReadOnly(True)
        self.setUndoRedoEnabled(False)
        self.setMouseTracking(True)
        self.setTextInteractionFlags(QtCore.Qt.NoTextInteraction)
        self.setCursor(QtCore.Qt.ArrowCursor)
        self.viewport().setCursor(QtCore.Qt.ArrowCursor)
        self.setFrameShape(QtWidgets.QFrame.NoFrame)
        self.setAcceptDrops(False)
        self.tokens = []
        self.sel = np.zeros(0, dtype=np.uint8)
        self.spans = []             # (start, end) char positions of each token, or None for a hidden one
        self.painted = []           # the look each token has on the page now (see paint)
        self.proposed = np.zeros(0, dtype=np.uint8)   # 1 for the tokens of a passage proposed as a cut (an ad)
        self.proposed_labels = []   # (first, last, label) of each proposed passage, for the tooltip
        self.anchor = -1
        self.tail = -1
        self.dragged = False
        self.erase_gesture = False
        self.last = -1
        self.preview = (-1, -1)
        self.current = -1
        self.history, self.future = [], []
        self.tool = "highlight"
        self.mode = "keep"
        self.origin = ""
        self.scroll_dir = 0
        self.scroll_timer = QtCore.QTimer(self)
        self.scroll_timer.timeout.connect(self._autoscroll)
        self.click_timer = QtCore.QTimer(self)
        self.click_timer.setSingleShot(True)
        self.click_timer.timeout.connect(self._single_click)
        self.pending_seek = None

    # ---- building the document ----
    def set_tokens(self, tokens, ranges, origin="", struck=()):
        self.tokens = tokens
        self.origin = origin
        self.sel = np.zeros(len(tokens), dtype=np.uint8)
        self.proposed = np.zeros(len(tokens), dtype=np.uint8)
        self.proposed_labels = []
        for value, rr in ((1, ranges), (STRUCK, struck if self.mode == "keep" else ())):
            for a, b in rr:
                self.sel[max(0, a):min(len(tokens) - 1, b) + 1] = value
        self.history, self.future = [], []
        self.last = -1
        self.current = -1
        self.rebuild()

    def rebuild(self):
        """The text from the tokens: a paragraph per sentence or long pause, its time in front."""
        bar = self.verticalScrollBar()
        keep_scroll = len(self.spans) == len(self.tokens) and len(self.tokens) > 0
        top_tok = self.token_at(QtCore.QPoint(GUTTER + 16, 16)) if keep_scroll else -1
        old_ratio = (bar.value() / bar.maximum()) if (keep_scroll and bar.maximum() > 0) else 0.0
        self.clear()
        self.spans = [None] * len(self.tokens)
        self.painted = [None] * len(self.tokens)
        if not self.tokens:
            return
        doc = self.document()
        opt = doc.defaultTextOption()
        opt.setTabStopDistance(GUTTER)
        doc.setDefaultTextOption(opt)
        cur = QtGui.QTextCursor(doc)
        pt = self.main.page_pt + (2 if self.main.reading else 0)
        time_fmt = QtGui.QTextCharFormat()
        time_fmt.setForeground(QtGui.QColor(INK2))
        time_fmt.setFontFamily(self.main.mono)
        time_fmt.setFontPointSize(max(7.0, pt * 0.62))
        word_fmt = QtGui.QTextCharFormat()
        word_fmt.setFontFamily(self.main.serif)
        word_fmt.setFontPointSize(pt)
        word_fmt.setForeground(QtGui.QColor(INK))
        pause_fmt = QtGui.QTextCharFormat()
        pause_fmt.setForeground(QtGui.QColor(INK2))
        pause_fmt.setFontFamily(SANS_FAMILY)
        pause_fmt.setFontPointSize(max(7.0, pt * 0.68))
        pause_fmt.setBackground(QtGui.QColor(PAUSE_BG))
        # a hanging indent: the time sits in a column of its own, the lines of the paragraph align after it
        block_fmt = QtGui.QTextBlockFormat()
        block_fmt.setLeftMargin(GUTTER)
        block_fmt.setTextIndent(-GUTTER)
        block_fmt.setBottomMargin(pt * 1.1)
        block_fmt.setLineHeight(150 if "Literata" in self.main.serif else 175, QtGui.QTextBlockFormat.ProportionalHeight)
        cur.setBlockFormat(block_fmt)
        # one edit for the whole text: the page is laid out once, not at every word
        cur.beginEditBlock()
        space_fmt = QtGui.QTextCharFormat()
        open_block = False
        chars, prev_sentence, prev_end = 0, None, 0.0
        label_without = {"subtitles": _("without words"), "transcription": _("without words")}.get(self.origin, _("without words"))
        first = True
        for i, (t, d, f, s) in enumerate(self.tokens):
            if t is None:
                if not first:
                    cur.insertBlock(block_fmt)
                first = False
                open_block = False
                tf = QtGui.QTextCharFormat(time_fmt)
                tf.setProperty(QtGui.QTextFormat.UserProperty, float(d))
                cur.insertText(stamp(d) + "\t", tf)
                where = _("Start") + " · " if i == 0 else (_("End") + " · " if i == len(self.tokens) - 1 else "")
                start = cur.position()
                cur.insertText(f" {where}{plain(f - d) if f - d >= 60 else f'{f - d:.1f} s'} {label_without} ", pause_fmt)
                self.spans[i] = (start, cur.position())
                self.painted[i] = self.PLAIN
                continue
            gap = d - prev_end
            new_sentence = s != prev_sentence
            if not open_block or starts_paragraph(gap, new_sentence, chars):
                if not first:
                    cur.insertBlock(block_fmt)
                first = False
                tf = QtGui.QTextCharFormat(time_fmt)
                tf.setProperty(QtGui.QTextFormat.UserProperty, float(d))
                cur.insertText(stamp(d) + "\t", tf)
                open_block, chars = True, 0
            start = cur.position()
            cur.insertText(t, word_fmt)
            self.spans[i] = (start, cur.position())
            self.painted[i] = self.PLAIN
            cur.insertText(" ", space_fmt)
            chars += len(t) + 1
            prev_sentence, prev_end = s, f
        self.paint(0, len(self.tokens) - 1)
        cur.endEditBlock()
        if keep_scroll:
            if 0 <= top_tok < len(self.spans) and self.spans[top_tok]:
                tc = QtGui.QTextCursor(doc)
                tc.setPosition(self.spans[top_tok][0])
                rect = self.cursorRect(tc)
                bar.setValue(max(0, bar.value() + rect.top() - 16))
            elif old_ratio > 0 and bar.maximum() > 0:
                bar.setValue(int(round(old_ratio * bar.maximum())))

    def plain_text(self):
        """The transcript as paragraphs, without the passages without words."""
        paras, cur, prev_sentence, prev_end, chars = [], [], None, 0.0, 0
        for t, d, f, sn in self.tokens:
            if t is None:
                if cur:
                    paras.append(_join_words(cur))
                    cur, chars = [], 0
                continue
            gap = d - prev_end
            new_sentence = sn != prev_sentence
            if cur and starts_paragraph(gap, new_sentence, chars):
                paras.append(_join_words(cur))
                cur, chars = [], 0
            cur.append(t)
            chars += len(t) + 1
            prev_sentence, prev_end = sn, f
        if cur:
            paras.append(_join_words(cur))
        return "\n\n".join(p.replace("\u00a0", " ") for p in paras) + "\n"

    # ---- painting ----
    PLAIN = (0, False, False, False, False, False, False, False)

    def paint(self, a, b):
        """The words of [a, b] shown as they are now. Only the words whose look changes are touched,
        and all of them in one edit: a long recording stays quick under a long drag."""
        n = len(self.tokens)
        a, b = max(0, a - 1), min(n - 1, b + 1)
        if b < a:
            return
        cur = QtGui.QTextCursor(self.document())
        pa, pb = self.preview
        pt = self.main.page_pt + (2 if self.main.reading else 0)
        cut = self.mode == "cut"
        erase = self.erase_gesture
        striking = self.pen() == STRUCK
        sel, spans, painted = self.sel, self.spans, self.painted
        proposed = self.proposed if len(self.proposed) == n else np.zeros(n, dtype=np.uint8)
        editing = False
        for i in range(a, b + 1):
            span = spans[i]
            if not span:
                continue
            value = int(sel[i])
            selected = value != 0
            in_preview = pa <= i <= pb
            nxt = spans[i + 1] if i + 1 < n else None
            joined = bool(nxt and nxt[0] == span[1] + 1
                          and ((selected and sel[i + 1] == value and not in_preview) or (in_preview and i + 1 <= pb)))
            marked = selected or in_preview
            # pink and struck through: everything marked in the cut mode, the other pen in the keep mode
            pink = (cut or striking) if in_preview else (selected and (cut or value == STRUCK))
            ad = bool(proposed[i])
            ad_joined = bool(ad and not joined and nxt and nxt[0] == span[1] + 1 and proposed[i + 1] and not marked and not sel[i + 1])
            key = (value, in_preview, in_preview and erase, marked and pink, i == self.current, joined, ad, ad_joined)
            if painted[i] == key:
                continue
            painted[i] = key
            if not editing:
                cur.beginEditBlock()
                editing = True
            fmt = QtGui.QTextCharFormat()
            pause = self.tokens[i][0] is None
            if pause:
                fmt.setForeground(QtGui.QColor(INK2))
                fmt.setFontFamily(SANS_FAMILY)
                fmt.setFontPointSize(max(7.0, pt * 0.68))
                fmt.setBackground(QtGui.QColor(PAUSE_BG))
            else:
                fmt.setForeground(QtGui.QColor(INK))
                fmt.setFontFamily(self.main.serif)
                fmt.setFontPointSize(pt)
            if in_preview:
                if erase:
                    fmt.setBackground(QtGui.QColor(GOMME))
                    fmt.setForeground(QtGui.QColor(INK2))
                else:
                    fmt.setBackground(QtGui.QColor(RAYE_PRE if pink else STABILO_PRE))
                    if striking and not pause:
                        fmt.setFontStrikeOut(True)
            elif selected:
                if pink:
                    fmt.setBackground(QtGui.QColor(RAYE))
                    fmt.setForeground(QtGui.QColor(RAYE_INK))
                    fmt.setFontStrikeOut(not pause)
                else:
                    fmt.setBackground(QtGui.QColor(STABILO))
                    fmt.setForeground(QtGui.QColor(INK))
            elif ad:
                fmt.setBackground(QtGui.QColor(AD_TINT))
            if ad:
                fmt.setFontUnderline(True)
                fmt.setUnderlineStyle(QtGui.QTextCharFormat.DotLine)
                fmt.setUnderlineColor(QtGui.QColor(AD_LINE))
            if i == self.current:
                fmt.setFontUnderline(True)
                fmt.setUnderlineStyle(QtGui.QTextCharFormat.SingleUnderline)
                fmt.setUnderlineColor(QtGui.QColor(CURRENT))
            cur.setPosition(span[0])
            cur.setPosition(span[1], QtGui.QTextCursor.KeepAnchor)
            cur.setCharFormat(fmt)
            # the space after a word: highlighted with it when the next word is highlighted too,
            # so that a passage reads as one stroke of the pen
            if nxt and nxt[0] == span[1] + 1:
                sp = QtGui.QTextCharFormat()
                if joined:
                    sp.setBackground(fmt.background())
                    sp.setFontStrikeOut(fmt.fontStrikeOut())
                elif ad_joined:
                    sp.setBackground(QtGui.QColor(AD_TINT))
                if ad and proposed[i + 1]:
                    sp.setFontUnderline(True)
                    sp.setUnderlineStyle(QtGui.QTextCharFormat.DotLine)
                    sp.setUnderlineColor(QtGui.QColor(AD_LINE))
                cur.setPosition(span[1])
                cur.setPosition(span[1] + 1, QtGui.QTextCursor.KeepAnchor)
                cur.setCharFormat(sp)
        if editing:
            cur.endEditBlock()

    def set_mode(self, mode, push_undo=False):
        self.mode = mode
        if mode == "cut" and len(self.sel) and (self.sel == STRUCK).any():
            if push_undo:
                self.history.append(self.sel.copy())
                if len(self.history) > 200:
                    self.history.pop(0)
                self.future = []
            # what was struck out of a kept passage is kept once the highlighting means "cut"
            self.sel[self.sel == STRUCK] = 0
        self.paint(0, len(self.tokens) - 1)

    def pen(self):
        """The mark a stroke leaves: the other pen strikes out of what is kept (the keep mode only)."""
        return STRUCK if self.tool == "strike" and self.mode == "keep" else 1

    def struck_ranges(self):
        """The passages struck out inside what is kept, [first, last] each."""
        r, a = [], -1
        n = len(self.tokens)
        for i in range(n + 1):
            s = i < n and self.sel[i] == STRUCK
            if s and a < 0:
                a = i
            if not s and a >= 0:
                r.append([a, i - 1])
                a = -1
        return r

    def set_proposed(self, items):
        """The passages proposed as cuts: [(first, last, label)], painted tinted with a dotted line."""
        n = len(self.tokens)
        new = np.zeros(n, dtype=np.uint8)
        for a, b, _label in items:
            new[a:b + 1] = 1
        old = self.proposed if len(self.proposed) == n else np.zeros(n, dtype=np.uint8)
        self.proposed, self.proposed_labels = new, list(items)
        diff = np.nonzero(old != new)[0]
        if len(diff):
            self.paint(int(diff[0]), int(diff[-1]))

    def cut_passages(self, ranges):
        """The passages cut as a stroke of the pen would cut them: one step for Undo."""
        new = with_cuts(self.sel, self.mode, ranges)
        if (new == self.sel).all():
            return
        self.history.append(self.sel.copy())
        if len(self.history) > 200:
            self.history.pop(0)
        self.future = []
        self.sel = new
        self.paint(0, len(self.tokens) - 1)
        self.changed.emit()

    def viewportEvent(self, e):
        # a word of a proposed passage says why it is proposed
        if e.type() == QtCore.QEvent.ToolTip and self.proposed_labels:
            i = self.token_at(e.pos())
            label = next((lab for a, b, lab in self.proposed_labels if a <= i <= b), None) if i >= 0 else None
            if label:
                QtWidgets.QToolTip.showText(e.globalPos(), label, self.viewport())
            else:
                QtWidgets.QToolTip.hideText()
                e.ignore()
            return True
        return super().viewportEvent(e)

    def ranges(self):
        r, a = [], -1
        n = len(self.tokens)
        for i in range(n + 1):
            s = i < n and self.sel[i] == 1
            if s and a < 0:
                a = i
            if not s and a >= 0:
                r.append([a, i - 1])
                a = -1
        return r

    def change(self, a, b, value):
        if a > b:
            a, b = b, a
        if not (self.sel[a:b + 1] != value).any():
            return
        self.history.append(self.sel.copy())
        if len(self.history) > 200:
            self.history.pop(0)
        self.future = []
        self.sel[a:b + 1] = value
        self.paint(a, b)
        self.changed.emit()

    def undo(self):
        if not self.history:
            return
        self.future.append(self.sel.copy())
        self.sel = self.history.pop()
        self.paint(0, len(self.tokens) - 1)
        self.changed.emit()

    def redo(self):
        if not self.future:
            return
        self.history.append(self.sel.copy())
        self.sel = self.future.pop()
        self.paint(0, len(self.tokens) - 1)
        self.changed.emit()

    def set_current(self, t):
        """The word being played: found by time, shown underlined, scrolled into view."""
        if not self.tokens:
            return
        lo, hi, r = 0, len(self.tokens) - 1, -1
        while lo <= hi:
            m = (lo + hi) >> 1
            if self.tokens[m][1] <= t:
                r = m
                lo = m + 1
            else:
                hi = m - 1
        if r == self.current:
            return
        old, self.current = self.current, r
        if old >= 0:
            self.paint(old, old)
        if r >= 0:
            self.paint(r, r)
            if self.anchor < 0 and self.spans[r]:
                cur = QtGui.QTextCursor(self.document())
                cur.setPosition(self.spans[r][0])
                rect = self.cursorRect(cur)
                vh = self.viewport().height()
                if rect.bottom() > vh - 40 or rect.top() < 10:
                    bar = self.verticalScrollBar()
                    bar.setValue(bar.value() + rect.top() - int(vh * 0.3))

    # ---- the mouse ----
    def token_at(self, pos):
        cur = self.cursorForPosition(pos)
        p = cur.position()
        # the token whose span contains p (a click just after the word counts for the word)
        lo, hi = 0, len(self.tokens) - 1
        while lo <= hi:
            m = (lo + hi) >> 1
            span = self.spans[m]
            if span is None:
                return -1
            if p < span[0]:
                hi = m - 1
            elif p > span[1]:
                lo = m + 1
            else:
                return m
        return -1

    def strike_silences(self):
        """Every passage without words marked at once (the cut mode)."""
        free = [i for i, t in enumerate(self.tokens) if t[0] is None and not self.sel[i]]
        if not free:
            return
        self.history.append(self.sel.copy())
        self.future = []
        for i in free:
            self.sel[i] = 1
        self.paint(0, len(self.tokens) - 1)
        self.changed.emit()

    def clear_all(self):
        if not self.tokens or not self.sel.any():
            return
        self.history.append(self.sel.copy())
        self.future = []
        self.sel[:] = 0
        self.paint(0, len(self.tokens) - 1)
        self.changed.emit()

    def mousePressEvent(self, e):
        if e.button() != QtCore.Qt.LeftButton or not self.tokens:
            return
        i = self.token_at(e.pos())
        if i < 0:
            # the time in front of a paragraph: the sound goes there
            fmt = self.cursorForPosition(e.pos()).charFormat()
            if fmt.hasProperty(QtGui.QTextFormat.UserProperty):
                self.seek.emit(fmt.doubleProperty(QtGui.QTextFormat.UserProperty))
            return
        self.erase_gesture = (self.tool == "erase") != bool(e.modifiers() & QtCore.Qt.AltModifier)
        if e.modifiers() & QtCore.Qt.ShiftModifier and self.last >= 0:
            self.change(self.last, i, 0 if self.erase_gesture else self.pen())
            self.last = i
            return
        self.anchor = self.tail = i
        self.dragged = False

    def mouseMoveEvent(self, e):
        if self.anchor < 0:
            return
        y = e.pos().y()
        h = self.viewport().height()
        self.scroll_dir = -1 if y < 40 else (1 if y > h - 40 else 0)
        if self.scroll_dir and not self.scroll_timer.isActive():
            self.scroll_timer.start(30)
        i = self.token_at(e.pos())
        if i < 0 or i == self.tail:
            return
        self.tail = i
        if self.tail != self.anchor:
            self.dragged = True
        if self.dragged:
            self.show_preview(min(self.anchor, self.tail), max(self.anchor, self.tail))

    def _autoscroll(self):
        if not self.scroll_dir or self.anchor < 0:
            self.scroll_timer.stop()
            return
        bar = self.verticalScrollBar()
        bar.setValue(bar.value() + self.scroll_dir * 12)
        pos = self.viewport().mapFromGlobal(QtGui.QCursor.pos())
        i = self.token_at(pos)
        if i >= 0 and i != self.tail:
            self.tail = i
            if self.tail != self.anchor:
                self.dragged = True
            if self.dragged:
                self.show_preview(min(self.anchor, self.tail), max(self.anchor, self.tail))

    def show_preview(self, a, b):
        pa, pb = self.preview
        self.preview = (a, b)
        if pa < 0:
            self.paint(a, b)
            return
        # only the words that enter or leave the stroke
        if a != pa:
            self.paint(min(a, pa), max(a, pa))
        if b != pb:
            self.paint(min(b, pb), max(b, pb))

    def mouseReleaseEvent(self, e):
        if self.anchor < 0:
            return
        a, b, dragged = self.anchor, self.tail, self.dragged
        self.anchor = -1
        self.scroll_dir = 0
        pa, pb = self.preview
        self.preview = (-1, -1)
        if pa >= 0:
            self.paint(pa, pb)
        if dragged:
            self.change(a, b, 0 if self.erase_gesture else self.pen())
            self.last = b
        elif self.tokens[a][0] is None:
            self.last = a
            pen = self.pen()
            self.change(a, a, 0 if (self.erase_gesture or self.sel[a] == pen) else pen)
        else:
            self.last = a
            # a double click must not start the sound: the click waits for the second one
            self.pending_seek = self.tokens[a][1]
            self.click_timer.start(QtWidgets.QApplication.doubleClickInterval())

    def _single_click(self):
        if self.pending_seek is not None:
            t, self.pending_seek = self.pending_seek, None
            self.seek.emit(t)

    def mouseDoubleClickEvent(self, e):
        self.click_timer.stop()
        self.pending_seek = None
        i = self.token_at(e.pos())
        if i < 0 or self.tokens[i][0] is None:
            return
        a = b = i
        while a > 0 and self.tokens[a - 1][3] == self.tokens[i][3] and self.tokens[a - 1][0] is not None:
            a -= 1
        while b < len(self.tokens) - 1 and self.tokens[b + 1][3] == self.tokens[i][3] and self.tokens[b + 1][0] is not None:
            b += 1
        pen = self.pen()
        full = all(self.sel[k] == pen for k in range(a, b + 1))
        self.change(a, b, 0 if (full or self.tool == "erase") else pen)

    def wheelEvent(self, e):
        super().wheelEvent(e)


# ------------------------------------------------------------------------------------------
# Background work
# ------------------------------------------------------------------------------------------

class Worker(QtCore.QObject):
    done = QtCore.pyqtSignal(object)
    failed = QtCore.pyqtSignal(str)
    progress = QtCore.pyqtSignal(float, str)

    def __init__(self, fn):
        super().__init__()
        self.fn = fn
        self.cancelled = False

    @QtCore.pyqtSlot()
    def run(self):
        try:
            self.done.emit(self.fn(self))
        except (Cancelled, InterruptedError):
            self.failed.emit("")
        except Exception as ex:          # noqa: BLE001
            self.failed.emit(str(ex)[:600] or ex.__class__.__name__)


# ------------------------------------------------------------------------------------------
# The window
# ------------------------------------------------------------------------------------------

class Passages(QtWidgets.QListWidget):
    """The passages of the edit: time, words, length, and a × to drop one."""
    dropped = QtCore.pyqtSignal(int)
    chosen = QtCore.pyqtSignal(int)

    def __init__(self):
        super().__init__()
        self.setObjectName("passages")
        self.setFrameShape(QtWidgets.QFrame.NoFrame)
        self.setSelectionMode(QtWidgets.QAbstractItemView.NoSelection)
        self.setVerticalScrollMode(QtWidgets.QAbstractItemView.ScrollPerPixel)
        self.setMouseTracking(True)
        self.setItemDelegate(PassageDelegate(self))
        self.setCursor(QtCore.Qt.PointingHandCursor)

    def mousePressEvent(self, e):
        item = self.itemAt(e.pos())
        if item is None or e.button() != QtCore.Qt.LeftButton:
            return
        row = self.row(item)
        if e.pos().x() > self.viewport().width() - 30 or QtWidgets.QApplication.keyboardModifiers() & QtCore.Qt.ControlModifier:
            self.dropped.emit(row)
        else:
            self.chosen.emit(row)


class PassageDelegate(QtWidgets.QStyledItemDelegate):
    def __init__(self, view):
        super().__init__(view)
        self.view = view

    def sizeHint(self, option, index):
        fm = QtGui.QFontMetrics(option.font)
        return QtCore.QSize(option.rect.width(), fm.lineSpacing() * 2 + 18)

    def paint(self, painter, option, index):
        t, dur, text, hover = index.data(QtCore.Qt.UserRole + 1)
        r = option.rect.adjusted(10, 6, -8, -6)
        painter.save()
        if option.state & QtWidgets.QStyle.State_MouseOver:
            painter.setPen(QtCore.Qt.NoPen)
            painter.setBrush(QtGui.QColor("#181b22"))
            painter.drawRoundedRect(option.rect.adjusted(4, 1, -4, -1), 9, 9)
        mono = QtGui.QFont(self.view.window().mono, max(7, int(option.font.pointSize() * 0.9)))
        painter.setFont(mono)
        painter.setPen(QtGui.QColor(C_ACCENT))
        painter.drawText(QtCore.QRect(r.left(), r.top(), 64, r.height()), QtCore.Qt.AlignLeft | QtCore.Qt.AlignTop, stamp(t))
        small = QtGui.QFont(option.font)
        small.setPointSizeF(max(7.0, option.font.pointSizeF() * 0.85))
        painter.setFont(small)
        painter.setPen(QtGui.QColor(C_MUTED))
        painter.drawText(QtCore.QRect(r.right() - 90, r.top(), 60, r.height()), QtCore.Qt.AlignRight | QtCore.Qt.AlignTop, plain(dur))
        painter.setFont(QtGui.QFont(option.font.family(), option.font.pointSize() + 2))
        painter.drawText(QtCore.QRect(r.right() - 20, r.top() - 2, 20, r.height()), QtCore.Qt.AlignRight | QtCore.Qt.AlignTop, "×")
        painter.setFont(option.font)
        painter.setPen(QtGui.QColor(C_TEXT))
        box = QtCore.QRect(r.left() + 66, r.top(), r.width() - 66 - 96, r.height())
        painter.setClipRect(box)
        painter.drawText(box, QtCore.Qt.AlignLeft | QtCore.Qt.AlignTop | QtCore.Qt.TextWordWrap, text)
        painter.restore()


class Recent(QtWidgets.QFrame):
    """One line of the « Resume » list on the home page."""
    clicked = QtCore.pyqtSignal(str)

    def __init__(self, source, kind, duration, present):
        super().__init__()
        self.source = source
        self.setObjectName("recent")
        self.setProperty("absent", not present)
        h = QtWidgets.QHBoxLayout(self)
        h.setContentsMargins(14, 9, 14, 9)
        h.setSpacing(12)
        name = QtWidgets.QLabel(Path(source).name)
        name.setObjectName("recentName")
        name.setSizePolicy(QtWidgets.QSizePolicy.Ignored, QtWidgets.QSizePolicy.Preferred)
        detail = QtWidgets.QLabel((_("Video") if kind == "video" else _("Recording")) + " · " + plain(duration))
        detail.setObjectName("muted")
        h.addWidget(name, 1)
        h.addWidget(detail)
        self.setToolTip(source)
        if present:
            self.setCursor(QtCore.Qt.PointingHandCursor)

    def mousePressEvent(self, e):
        if e.button() == QtCore.Qt.LeftButton and not self.property("absent"):
            self.clicked.emit(self.source)


# ------------------------------------------------------------------------------------------
# The subtitle editor: a table of cues, the text of each one edited in place
# ------------------------------------------------------------------------------------------
class CueModel(QtCore.QAbstractTableModel):
    START, END, PACE, TEXT, ORIGINAL = range(5)

    def __init__(self, editor):
        super().__init__()
        self.editor = editor
        self.cues = []
        self.original = None        # the tokens of the original text, beside a translation's cues
        self.current = -1
        self.cache = {}

    def reset(self, cues, original):
        self.beginResetModel()
        self.cues, self.original, self.cache, self.current = cues, original, {}, -1
        self.endResetModel()

    def rowCount(self, parent=QtCore.QModelIndex()):
        return 0 if parent.isValid() else len(self.cues)

    def columnCount(self, parent=QtCore.QModelIndex()):
        return 5 if self.original is not None else 4

    def headerData(self, section, orientation, role=QtCore.Qt.DisplayRole):
        if role == QtCore.Qt.DisplayRole:
            if orientation == QtCore.Qt.Horizontal:
                return [_("Start"), _("End"), "c/s", _("Text"), _("Original")][section]
            return str(section + 1)
        if role == QtCore.Qt.ToolTipRole and orientation == QtCore.Qt.Horizontal and section == self.PACE:
            return _("characters a second")
        return None

    def flags(self, index):
        f = QtCore.Qt.ItemIsEnabled | QtCore.Qt.ItemIsSelectable
        if index.column() in (self.START, self.END, self.TEXT):
            f |= QtCore.Qt.ItemIsEditable
        return f

    def data(self, index, role=QtCore.Qt.DisplayRole):
        r, c = index.row(), index.column()
        if not 0 <= r < len(self.cues):
            return None
        a, b, text = self.cues[r]
        if role in (QtCore.Qt.DisplayRole, QtCore.Qt.EditRole):
            if c == self.START:
                return clock(a)
            if c == self.END:
                return clock(b)
            if c == self.PACE:
                return f"{cue_pace(self.cues[r]):.0f}" if b > a else "—"
            if c == self.TEXT:
                return text
            if r not in self.cache:
                self.cache[r] = words_during(self.original, a, b)
            return self.cache[r]
        if role == QtCore.Qt.BackgroundRole:
            if r == self.current:
                return QtGui.QColor(STABILO_PRE)
            issues = self.editor.issues(r)
            if any(level == "bad" for level, _t in issues):
                return QtGui.QColor(RAYE_PRE)
            if issues:
                return QtGui.QColor("#fbe4ad")
            return None
        if role == QtCore.Qt.ToolTipRole:
            notes = [t for _l, t in self.editor.issues(r)] + [pace_note(self.cues[r])]
            return "\n".join(t for t in notes if t) or None
        if role == QtCore.Qt.TextAlignmentRole:
            return int((QtCore.Qt.AlignRight if c in (self.START, self.END, self.PACE) else QtCore.Qt.AlignLeft) | QtCore.Qt.AlignTop)
        if role == QtCore.Qt.ForegroundRole and c == self.PACE:
            return QtGui.QColor(PACE_COLOURS[pace_level(self.cues[r])])
        if role == QtCore.Qt.ForegroundRole and c == self.ORIGINAL:
            return QtGui.QColor(INK2)
        if role == QtCore.Qt.FontRole and c in (self.START, self.END, self.PACE):
            if c == self.PACE and pace_level(self.cues[r]):
                font = QtGui.QFont(self.editor.mono_font)
                font.setBold(True)
                return font
            return self.editor.mono_font
        return None

    def setData(self, index, value, role=QtCore.Qt.EditRole):
        if role != QtCore.Qt.EditRole:
            return False
        r, c = index.row(), index.column()
        a, b, text = self.cues[r]
        if c == self.TEXT:
            new = "\n".join(" ".join(line.split()) for line in str(value).split("\n") if line.strip())
            if not new or new == text:
                return False
            self.editor.snapshot()
            self.cues[r][2] = new
        else:
            t = parse_clock(str(value))
            if t is None:
                return False
            t = round(t, 3)
            if c == self.START and (t == a or t >= b):
                return False
            if c == self.END and (t == b or t <= a):
                return False
            self.editor.snapshot()
            self.cues[r][0 if c == self.START else 1] = t
        self.editor.after_change()
        return True


class CueTextEditor(QtWidgets.QPlainTextEdit):
    """The text of one cue, edited in its cell: Enter splits the cue at the cursor, Shift+Enter
    breaks the line."""
    split = QtCore.pyqtSignal(str, int)

    def keyPressEvent(self, e):
        if e.key() in (QtCore.Qt.Key_Return, QtCore.Qt.Key_Enter):
            if e.modifiers() & QtCore.Qt.ShiftModifier:
                self.insertPlainText("\n")
            else:
                self.split.emit(self.toPlainText(), self.textCursor().position())
            return
        super().keyPressEvent(e)


class CueDelegate(QtWidgets.QStyledItemDelegate):
    split = QtCore.pyqtSignal(int, str, int)      # row, the text being typed, the cursor
    jump = QtCore.pyqtSignal(int)                  # edit this row next (Tab)

    def createEditor(self, parent, option, index):
        if index.column() != CueModel.TEXT:
            return super().createEditor(parent, option, index)
        ed = CueTextEditor(parent)
        ed.setFrameShape(QtWidgets.QFrame.NoFrame)
        ed.setVerticalScrollBarPolicy(QtCore.Qt.ScrollBarAlwaysOff)
        ed.row = index.row()
        ed.split.connect(lambda text, pos, ed=ed: self._split(ed, text, pos))
        return ed

    def _split(self, ed, text, pos):
        self.closeEditor.emit(ed, QtWidgets.QAbstractItemDelegate.NoHint)
        self.split.emit(ed.row, text, pos)

    def setEditorData(self, ed, index):
        if isinstance(ed, CueTextEditor):
            ed.setPlainText(index.data(QtCore.Qt.EditRole) or "")
            ed.moveCursor(QtGui.QTextCursor.End)
        else:
            super().setEditorData(ed, index)

    def setModelData(self, ed, model, index):
        if isinstance(ed, CueTextEditor):
            model.setData(index, ed.toPlainText(), QtCore.Qt.EditRole)
        else:
            super().setModelData(ed, model, index)

    def eventFilter(self, ed, ev):
        if isinstance(ed, CueTextEditor) and ev.type() == QtCore.QEvent.KeyPress and ev.key() in (QtCore.Qt.Key_Tab, QtCore.Qt.Key_Backtab):
            self.commitData.emit(ed)
            self.closeEditor.emit(ed, QtWidgets.QAbstractItemDelegate.NoHint)
            self.jump.emit(ed.row + (1 if ev.key() == QtCore.Qt.Key_Tab else -1))
            return True
        return super().eventFilter(ed, ev)


class CueEditor(QtWidgets.QWidget):
    changed = QtCore.pyqtSignal()
    seek = QtCore.pyqtSignal(float)
    recut = QtCore.pyqtSignal()
    shorten = QtCore.pyqtSignal()

    def __init__(self, main):
        super().__init__()
        self.main = main
        self.history, self.future = [], []
        self.edited = False
        self.duration = 0.0
        self.mono_font = QtGui.QFont(main.mono, 10)
        self.model = CueModel(self)
        v = QtWidgets.QVBoxLayout(self)
        v.setContentsMargins(20, 14, 20, 10)
        v.setSpacing(8)
        row = QtWidgets.QHBoxLayout()
        row.setSpacing(8)
        row.addWidget(main._btn(_("Re-cut from the text"), self.recut.emit, kind="paper"))
        row.addWidget(main._btn(_("Shorten what reads too fast…"), self.shorten.emit, kind="paper"))
        row.addStretch(1)
        v.addLayout(row)
        row = QtWidgets.QHBoxLayout()
        row.setSpacing(6)
        row.addWidget(main._btn(_("Split"), lambda: self.split_at(self.row()), kind="paper", tip=_("Split")))
        row.addWidget(main._btn(_("Merge with the next"), self.merge_next, kind="paper", tip="Ctrl+J"))
        row.addWidget(main._btn(_("Delete"), self.delete_cues, kind="paper", tip="Del"))
        row.addStretch(1)
        self.count = QtWidgets.QLabel("")
        self.count.setObjectName("muted")
        row.addWidget(self.count)
        v.addLayout(row)
        row = QtWidgets.QHBoxLayout()
        row.setSpacing(6)
        for which, name in ((0, _("Start")), (1, _("End"))):
            row.addWidget(main._btn(name + " −", lambda _c=False, w=which: self.nudge(w, -NUDGE), kind="paper", tip=f"{name} −{NUDGE:g} s"))
            row.addWidget(main._btn(name + " +", lambda _c=False, w=which: self.nudge(w, NUDGE), kind="paper", tip=f"{name} +{NUDGE:g} s"))
            row.addWidget(main._btn(name + " " + _("here"), lambda _c=False, w=which: self.set_edge(w, self.main.player.position() / 1000.0),
                                    kind="paper", tip=_("Start here") if which == 0 else _("End here")))
            if which == 0:
                row.addSpacing(10)
        row.addStretch(1)
        v.addLayout(row)
        hint = QtWidgets.QLabel(_("Enter splits the subtitle at the cursor, Shift+Enter breaks the line, Tab goes to the next one. A click on a subtitle plays from there; the buttons move its edges by a tenth of a second, or to the instant being played."))
        hint.setObjectName("muted")
        hint.setWordWrap(True)
        v.addWidget(hint)
        self.table = QtWidgets.QTableView()
        self.table.setModel(self.model)
        self.delegate = CueDelegate(self.table)
        self.table.setItemDelegate(self.delegate)
        self.delegate.split.connect(self.split_at)
        self.delegate.jump.connect(self.edit_row)
        self.table.setWordWrap(True)
        self.table.setShowGrid(False)
        self.table.setFrameShape(QtWidgets.QFrame.NoFrame)
        self.table.setSelectionBehavior(QtWidgets.QAbstractItemView.SelectRows)
        self.table.setSelectionMode(QtWidgets.QAbstractItemView.ExtendedSelection)
        self.table.setEditTriggers(QtWidgets.QAbstractItemView.DoubleClicked | QtWidgets.QAbstractItemView.SelectedClicked | QtWidgets.QAbstractItemView.EditKeyPressed)
        self.table.setVerticalScrollMode(QtWidgets.QAbstractItemView.ScrollPerPixel)
        self.table.verticalHeader().setSectionResizeMode(QtWidgets.QHeaderView.Fixed)
        self.table.horizontalHeader().setHighlightSections(False)
        self.table.clicked.connect(self._clicked)
        v.addWidget(self.table, 1)
        for keys, fn in (("Delete", self.delete_cues), ("Ctrl+J", self.merge_next),
                         ("Alt+Left", lambda: self.nudge(0, -NUDGE)), ("Alt+Right", lambda: self.nudge(0, NUDGE)),
                         ("Alt+Shift+Left", lambda: self.nudge(1, -NUDGE)), ("Alt+Shift+Right", lambda: self.nudge(1, NUDGE))):
            s = QtWidgets.QShortcut(QtGui.QKeySequence(keys), self.table)
            s.setContext(QtCore.Qt.WidgetWithChildrenShortcut)
            s.activated.connect(fn)
        self.refont()

    def commit_active(self):
        """Flushes an in-progress cell edit before exporting, saving, or switching views."""
        if self.table.state() == QtWidgets.QAbstractItemView.EditingState:
            ed = self.table.focusWidget()
            if ed is not None:
                self.delegate.commitData.emit(ed)
                self.delegate.closeEditor.emit(ed, QtWidgets.QAbstractItemDelegate.NoHint)

    # ---- what is shown ----
    def set_cues(self, cues, original, edited):
        self.history, self.future = [], []
        self.edited = bool(edited)
        self.model.reset([list(c) for c in cues], original)
        self._columns()
        self.refresh_count()

    def cues(self):
        return [list(c) for c in self.model.cues]

    def issues(self, r):
        return cue_issues(self.model.cues, r)

    def too_fast_rows(self):
        return [r for r, c in enumerate(self.model.cues) if pace_level(c) == 2]

    def refont(self):
        """The font of the page, a little smaller; two lines of text to a row."""
        pt = max(8, self.main.page_pt - 1)
        self.mono_font = QtGui.QFont(self.main.mono, max(8, pt - 3))
        fm = QtGui.QFontMetrics(QtGui.QFont(SANS_FAMILY, pt))
        self.table.verticalHeader().setDefaultSectionSize(fm.lineSpacing() * 2 + 14)
        self._columns()

    def _columns(self):
        head = self.table.horizontalHeader()
        fm = QtGui.QFontMetrics(self.mono_font)
        for col, chars in ((CueModel.START, 11), (CueModel.END, 11), (CueModel.PACE, 4)):
            head.setSectionResizeMode(col, QtWidgets.QHeaderView.Fixed)
            self.table.setColumnWidth(col, fm.horizontalAdvance("0") * chars + 16)
        head.setSectionResizeMode(CueModel.TEXT, QtWidgets.QHeaderView.Stretch)
        if self.model.columnCount() > CueModel.ORIGINAL:
            head.setSectionResizeMode(CueModel.ORIGINAL, QtWidgets.QHeaderView.Stretch)

    def refresh_count(self):
        n = len(self.model.cues)
        self.count.setText(_("%1 subtitles", n) + (" · " + _("edited by hand") if self.edited else ""))

    # ---- the history ----
    def snapshot(self):
        self.history.append(self.cues())
        del self.history[:-200]
        self.future.clear()

    def after_change(self):
        self.model.cache.clear()
        self.edited = True
        n = self.model.rowCount()
        if n:
            self.model.dataChanged.emit(self.model.index(0, 0), self.model.index(n - 1, self.model.columnCount() - 1))
        self.refresh_count()
        self.changed.emit()

    def _restore(self, cues):
        row = self.row()
        self.model.reset(cues, self.model.original)
        self.edited = True
        self.select(min(row, len(cues) - 1))
        self.refresh_count()
        self.changed.emit()

    def undo(self):
        if self.history:
            self.future.append(self.cues())
            self._restore(self.history.pop())

    def redo(self):
        if self.future:
            self.history.append(self.cues())
            self._restore(self.future.pop())

    # ---- the rows ----
    def row(self):
        idx = self.table.currentIndex()
        return idx.row() if idx.isValid() else -1

    def selected_rows(self):
        rows = sorted({i.row() for i in self.table.selectionModel().selectedRows()})
        return rows or ([self.row()] if self.row() >= 0 else [])

    def select(self, r):
        if 0 <= r < len(self.model.cues):
            idx = self.model.index(r, CueModel.TEXT)
            self.table.setCurrentIndex(idx)
            self.table.scrollTo(idx)

    def _clicked(self, idx):
        if self.table.state() != QtWidgets.QAbstractItemView.EditingState and idx.isValid():
            self.seek.emit(self.model.cues[idx.row()][0])

    def edit_row(self, r):
        if 0 <= r < len(self.model.cues):
            self.select(r)
            self.table.edit(self.model.index(r, CueModel.TEXT))

    def set_current(self, t):
        """The subtitle being played, marked and kept in view (unless one is being edited)."""
        k = cue_at(self.model.cues, t)
        if k == self.model.current:
            return
        old, self.model.current = self.model.current, k
        for r in (old, k):
            if r >= 0:
                self.model.dataChanged.emit(self.model.index(r, 0), self.model.index(r, self.model.columnCount() - 1), [QtCore.Qt.BackgroundRole])
        if k >= 0 and self.table.state() != QtWidgets.QAbstractItemView.EditingState:
            self.table.scrollTo(self.model.index(k, 0))

    # ---- the changes ----
    def apply_texts(self, texts):
        """New texts for some rows (the model's shortening)."""
        self.snapshot()
        for r, text in texts.items():
            if 0 <= r < len(self.model.cues):
                self.model.cues[r][2] = text
        self.after_change()

    def split_at(self, row, text=None, pos=None):
        """Two cues out of one: at the cursor while typing, at the space nearest the middle otherwise;
        the time is shared in proportion to the letters."""
        cues = self.model.cues
        if not 0 <= row < len(cues):
            return
        a, b, cur = cues[row]
        if text is None:
            text = " ".join(cur.split())
            spaces = [i for i, ch in enumerate(text) if ch == " "]
            if spaces:
                pos = min(spaces, key=lambda i: abs(i - len(text) / 2.0))
            else:
                cjk_cuts = [i for i in range(1, len(text)) if _is_cjk(text[i - 1]) or _is_cjk(text[i])]
                if not cjk_cuts:
                    return
                pos = min(cjk_cuts, key=lambda i: abs(i - len(text) / 2.0) - (4 if text[i - 1] in PUNCTUATION else 0))
        elif 0 < pos < len(text) and not text[pos - 1].isspace() and not text[pos].isspace() and not (_is_cjk(text[pos - 1]) or _is_cjk(text[pos])):
            # inside a word: the cut goes to the nearest space before it (after it when there is none)
            before = max(text.rfind(" ", 0, pos), text.rfind("\n", 0, pos))
            after = min(i for i in (text.find(" ", pos), text.find("\n", pos), len(text)) if i >= 0)
            pos = before + 1 if before >= 0 else after
        left, right = " ".join(text[:pos].split()), " ".join(text[pos:].split())
        if not left or not right:
            return
        self.snapshot()
        cut = a + (b - a) * len(left) / (len(left) + len(right))
        end = round(max(a + 0.3, cut - 0.05), 3)
        self.model.beginInsertRows(QtCore.QModelIndex(), row + 1, row + 1)
        cues[row] = [a, end, two_lines(left)]
        cues.insert(row + 1, [round(max(end + 0.05, cut), 3), b, two_lines(right)])
        self.model.endInsertRows()
        self.after_change()
        self.select(row + 1)

    def merge_next(self):
        row, cues = self.row(), self.model.cues
        if row < 0 or row + 1 >= len(cues):
            return
        self.snapshot()
        a, _b, t1 = cues[row]
        _a2, b, t2 = cues[row + 1]
        self.model.beginRemoveRows(QtCore.QModelIndex(), row + 1, row + 1)
        cues[row] = [a, b, two_lines(" ".join((t1 + " " + t2).split()))]
        del cues[row + 1]
        self.model.endRemoveRows()
        self.after_change()
        self.select(row)

    def delete_cues(self):
        rows = self.selected_rows()
        if not rows:
            return
        self.snapshot()
        for r in reversed(rows):
            self.model.beginRemoveRows(QtCore.QModelIndex(), r, r)
            del self.model.cues[r]
            self.model.endRemoveRows()
        self.after_change()
        self.select(min(rows[0], len(self.model.cues) - 1))

    def set_edge(self, which, t):
        row = self.row()
        if row < 0:
            return
        a, b, _text = self.model.cues[row]
        t = round(max(0.0, min(t, self.duration or t)), 3)
        new = max(0.0, min(t, b - 0.3)) if which == 0 else max(a + 0.3, t)
        if new == (a if which == 0 else b):
            return
        self.snapshot()
        self.model.cues[row][which] = round(new, 3)
        self.after_change()

    def nudge(self, which, delta):
        row = self.row()
        if row >= 0:
            self.set_edge(which, self.model.cues[row][which] + delta)


class Main(QtWidgets.QMainWindow):
    listening_ready = QtCore.pyqtSignal(str, str)     # the source, the copy to play in its place
    sponsorblock_ready = QtCore.pyqtSignal(str, object)   # the project folder, SponsorBlock's passages for its video

    def __init__(self, source=None, srt=None):
        super().__init__()
        self.listening_ready.connect(self.use_listening_copy)
        self.sponsorblock_ready.connect(self.on_sponsorblock)
        self.cfg = load_config()
        self.page_pt = int(self.cfg.get("page_pt", 14))
        self.serif = pick_font(SERIF_CANDIDATES, "serif")
        self.mono = pick_font(MONO_CANDIDATES, "monospace")
        self.project = None         # {source, type, duration, video, audio, dir}
        self.tokens = []
        self.cuts = []
        self.origin = ""
        self.estimated = False
        self.texts = {}             # "src" and each translated language → {tokens, origin, estimated, language}
        self.view = "src"           # the text on the page: "src" or a language code
        self.src_lang = ""
        self.cues = {}              # "src" and each language → {language, cues, edited}: the subtitles, once made or edited
        self.subs_mode = False      # the subtitle editor in place of the page
        self.overlay_src, self.overlay_idx = None, -1
        self.project_file = None    # the .rve.json this project was opened from or saved to
        self.detail = ""
        self.thread = None
        self.worker = None
        self.task = None
        self.previewing = -1
        self.wanted_seek = False
        self.media_ok = True
        self.reading = False
        self.mode_value = "keep"
        self.ads = {}               # ads.json of the project: {video, sponsorblock: [...], checked, dismissed: [...]}
        self.ad_text_times = []     # the passages of the original text that look like an ad, in seconds
        self.ad_items = []          # what the bar proposes now: (item, first, last) on the page's tokens
        self.ads_open = False       # the list of the proposals unfolded
        self.setup_active = None       # the getting-started row whose job runs, while one does
        self.setup_probe = {}
        self.setup_ok = {}             # the real tests that passed on this page: "ollama", "claude_code", "claude"
        self.setup_return = None
        self.probing_setup = False
        self.selection_origin = None
        self._project_burn = None
        self._loading_view = False
        self.setWindowTitle("Reader's Video Editor")
        self.setAcceptDrops(True)
        self.resize(1200, 780)
        self._build()
        self.apply_style()
        self.show_home()
        if source and is_url(source):
            QtCore.QTimer.singleShot(0, lambda: self.open_url(source, srt))
        elif source and source.endswith(PROJECT_EXT):
            QtCore.QTimer.singleShot(0, lambda: self.open_project_file(source))
        elif source:
            QtCore.QTimer.singleShot(0, lambda: self.open_source(source, srt))
        elif srt:
            beside = media_beside(srt)
            if beside:
                QtCore.QTimer.singleShot(0, lambda: self.open_source(beside, srt))
            else:
                self.h_srt.setText(srt)
                self.h_error.setText(_("This is a subtitle file: give the video or the recording it goes with as well."))
        elif not self.cfg.get("welcomed"):
            QtCore.QTimer.singleShot(0, self.show_setup)

    # ---- building ----
    def _btn(self, text, fn=None, kind=None, tip=None):
        b = QtWidgets.QPushButton(text)
        f = QtGui.QFont(SANS_FAMILY, 11)
        f.setWeight(QtGui.QFont.DemiBold)
        b.setFont(f)
        b.setAutoDefault(False)
        b.setCursor(QtCore.Qt.PointingHandCursor)
        if kind:
            b.setProperty("kind", kind)
        if tip:
            b.setToolTip(tip)
        if fn:
            b.clicked.connect(fn)
        return b

    def _menu_action(self, menu, text, fn, keys=None):
        """An entry of a menu; with `keys` its shortcut works in the main window (without
        stealing keys from modal dialogs), and the menu shows it."""
        act = menu.addAction(text, fn)
        if keys:
            act.setShortcut(QtGui.QKeySequence(keys))
            act.setShortcutContext(QtCore.Qt.WindowShortcut)
            self.addAction(act)
        return act

    def _segment(self, buttons):
        """Two or three buttons in one rounded frame, one of them active."""
        box = QtWidgets.QWidget()
        box.setObjectName("seg")
        h = QtWidgets.QHBoxLayout(box)
        h.setContentsMargins(0, 0, 0, 0)
        h.setSpacing(0)
        bold = QtGui.QFont(SANS_FAMILY, 11)
        bold.setWeight(QtGui.QFont.DemiBold)
        fm = QtGui.QFontMetrics(bold)
        for k, b in enumerate(buttons):
            b.setCheckable(True)
            b.setObjectName("segbtn")
            b.setProperty("side", "first" if k == 0 else ("last" if k == len(buttons) - 1 else "mid"))
            b.setMinimumWidth(fm.horizontalAdvance(b.text()) + 38)
            h.addWidget(b)
        return box

    def _build(self):
        self.views = QtWidgets.QStackedWidget()
        self.setCentralWidget(self.views)
        self._build_home()
        self._build_setup()
        self._build_workshop()
        # the player
        self.player = QMediaPlayer(self, QMediaPlayer.VideoSurface)
        self.player.setVideoOutput(self.video)
        self.player.setNotifyInterval(50)
        self.player.positionChanged.connect(self.on_position)
        self.player.stateChanged.connect(lambda _s: self.update_play_button())
        self.player.error.connect(self.on_media_error)
        self.player.durationChanged.connect(lambda d: self.slider.setMaximum(max(0, int(d))))
        # shortcuts

        def sc(keys, fn):
            s = QtWidgets.QShortcut(QtGui.QKeySequence(keys), self)
            s.setContext(QtCore.Qt.WindowShortcut)
            s.activated.connect(fn)

        def shop_sc(keys, fn, page_only=False):
            def run():
                if self.views.currentWidget() is not self.shop:
                    return
                if page_only and self.subs_mode:
                    return
                if self.subs_mode and self.editor.table.state() == QtWidgets.QAbstractItemView.EditingState:
                    return
                fw = QtWidgets.QApplication.focusWidget()
                if isinstance(fw, (QtWidgets.QLineEdit, QtWidgets.QPlainTextEdit, QtWidgets.QComboBox, QtWidgets.QAbstractSpinBox)):
                    return
                if isinstance(fw, QtWidgets.QTextEdit) and fw is not self.page:
                    return
                fn()
            sc(keys, run)

        sc("Ctrl+O", self.ask_open)
        sc("Ctrl+L", self.ask_url)
        shop_sc("Ctrl+Z", self.undo)
        shop_sc("Ctrl+Y", self.redo)
        shop_sc("Ctrl+Shift+Z", self.redo)
        shop_sc("Ctrl+U", lambda: self.b_subs.click())
        shop_sc("Ctrl+=", lambda: self.resize_text(1))
        shop_sc("Ctrl++", lambda: self.resize_text(1))
        shop_sc("Ctrl+-", lambda: self.resize_text(-1))
        shop_sc("Space", self.toggle_play)
        shop_sc("Left", lambda: self.go(self.player.position() / 1000.0 - 5, None), page_only=True)
        shop_sc("Right", lambda: self.go(self.player.position() / 1000.0 + 5, None), page_only=True)
        shop_sc("S", lambda: self.choose_tool("highlight"), page_only=True)
        shop_sc("G", lambda: self.choose_tool("erase"), page_only=True)
        shop_sc("X", lambda: self.choose_tool("strike") if self.mode_value == "keep" else None, page_only=True)
        sc("Ctrl+E", self.produce_or_stop)
        shop_sc("Ctrl+R", lambda: self.b_read.click())
        shop_sc("Ctrl+S", self.save_text)
        shop_sc("Ctrl+Shift+C", self.copy_text)
        self.position_timer = QtCore.QTimer(self)
        self.position_timer.timeout.connect(self.tick)
        self.position_timer.start(80)
        self.update_play_button()
        self.enable(False)

    def _build_home(self):
        home = QtWidgets.QScrollArea()
        home.setWidgetResizable(True)
        home.setFrameShape(QtWidgets.QFrame.NoFrame)
        inner = QtWidgets.QWidget()
        outer = QtWidgets.QVBoxLayout(inner)
        outer.setContentsMargins(24, 0, 24, 40)
        outer.addStretch(9)
        card = QtWidgets.QWidget()
        card.setObjectName("card")
        card.setMaximumWidth(680)
        v = QtWidgets.QVBoxLayout(card)
        v.setContentsMargins(0, 0, 0, 0)
        v.setSpacing(10)
        title = QtWidgets.QLabel("Reader's <span style=\"background:#ffe84a; color:#1b1a12\">&nbsp;Video&nbsp;</span> Editor")
        title.setObjectName("h1")
        title.setTextFormat(QtCore.Qt.RichText)
        v.addWidget(title)
        lead = QtWidgets.QLabel(_("Choose a video or a recording, or give the address of a video online. The text appears, you highlight what you keep, or what you remove, and the edit is made for you."))
        lead.setObjectName("lead")
        lead.setWordWrap(True)
        v.addWidget(lead)
        row = QtWidgets.QHBoxLayout()
        row.setSpacing(8)
        self.h_field = QtWidgets.QLineEdit()
        self.h_field.setPlaceholderText(_("File location, or address of a video (YouTube, X…)"))
        self.h_field.returnPressed.connect(self.home_open)
        row.addWidget(self.h_field, 1)
        row.addWidget(self._btn(_("Browse…"), self.ask_open))
        v.addLayout(row)
        # subtitles the person already has: the text comes from them, nothing is transcribed
        row = QtWidgets.QHBoxLayout()
        row.setSpacing(8)
        self.h_srt = QtWidgets.QLineEdit()
        self.h_srt.setPlaceholderText(_("Subtitles of this file (.srt), if you have them"))
        self.h_srt.returnPressed.connect(self.home_open)
        self.h_srt.setToolTip(_("With a subtitle file, the text comes from it: nothing is transcribed."))
        row.addWidget(self.h_srt, 1)
        row.addWidget(self._btn(_("Browse…"), self.ask_home_srt))
        v.addLayout(row)
        hint = QtWidgets.QLabel(_("With a subtitle file, the text comes from it: nothing is transcribed."))
        hint.setObjectName("muted")
        hint.setWordWrap(True)
        v.addWidget(hint)
        row = QtWidgets.QHBoxLayout()
        row.setSpacing(8)
        self.h_lang = QtWidgets.QComboBox()
        for code, name in LANGUAGES:
            self.h_lang.addItem(_("recognised automatically") if not code else name, code)
        self.h_lang.setCurrentIndex(0)
        self.h_lang.setToolTip(_("Spoken language"))
        self.h_model = QtWidgets.QComboBox()
        self.h_model.addItems(MODELS)
        self.h_model.setCurrentText(self.cfg.get("model", MODEL_DEFAULT))
        self.h_model.setToolTip(_("model"))
        lab = QtWidgets.QLabel(_("Spoken language"))
        lab.setObjectName("muted")
        row.addWidget(lab)
        row.addWidget(self.h_lang, 1)
        lab = QtWidgets.QLabel(_("model"))
        lab.setObjectName("muted")
        row.addWidget(lab)
        row.addWidget(self.h_model)
        v.addLayout(row)
        open_row = QtWidgets.QHBoxLayout()
        open_row.setSpacing(8)
        self.h_open = self._btn(_("Open"), self.home_open, kind="strong")
        open_row.addWidget(self.h_open)
        open_row.addStretch(1)
        # the language the transcription will be made in, on the button that starts it
        self.h_lang.currentIndexChanged.connect(lambda _i: self.name_home_open())
        self.h_srt.textChanged.connect(lambda _t: self.name_home_open())
        self.name_home_open()
        v.addLayout(open_row)
        self.h_sponsor = QtWidgets.QCheckBox(_("Ask SponsorBlock which passages of a YouTube video are ads"))
        self.h_sponsor.setChecked(bool(self.cfg.get("sponsorblock", True)))
        self.h_sponsor.toggled.connect(self.set_sponsorblock)
        v.addWidget(self.h_sponsor)
        hint = QtWidgets.QLabel(_("SponsorBlock is asked with only part of a fingerprint of the video's address: it cannot tell which video you are watching. The passages it knows are proposed as cuts; nothing is cut until you say so."))
        hint.setObjectName("muted")
        hint.setWordWrap(True)
        hint.setContentsMargins(23, 0, 0, 0)
        v.addWidget(hint)
        self.h_error = QtWidgets.QLabel("")
        self.h_error.setObjectName("danger")
        self.h_error.setTextFormat(QtCore.Qt.PlainText)
        self.h_error.setWordWrap(True)
        v.addWidget(self.h_error)
        # a download in progress
        self.h_follow = QtWidgets.QWidget()
        fv = QtWidgets.QVBoxLayout(self.h_follow)
        fv.setContentsMargins(0, 0, 0, 0)
        fv.setSpacing(6)
        self.h_gauge = QtWidgets.QProgressBar()
        self.h_gauge.setRange(0, 1000)
        self.h_gauge.setTextVisible(False)
        self.h_gauge.setFixedHeight(6)
        fv.addWidget(self.h_gauge)
        fr = QtWidgets.QHBoxLayout()
        self.h_msg = QtWidgets.QLabel("")
        self.h_msg.setObjectName("muted")
        self.h_msg.setTextFormat(QtCore.Qt.PlainText)
        self.h_msg.setWordWrap(True)
        fr.addWidget(self.h_msg, 1)
        fr.addWidget(self._btn(_("Stop"), self.produce_or_stop, kind="danger"))
        fv.addLayout(fr)
        self.h_follow.hide()
        v.addWidget(self.h_follow)
        self.h_resume = QtWidgets.QLabel(_("Resume"))
        self.h_resume.setObjectName("label")
        v.addWidget(self.h_resume)
        self.h_recents = QtWidgets.QVBoxLayout()
        self.h_recents.setSpacing(6)
        v.addLayout(self.h_recents)
        keys = QtWidgets.QLabel(_("Shortcuts: Space play/pause · ← → 5 s · S highlighter · G eraser · Ctrl+Z undo · Ctrl+R read · Ctrl+= Ctrl+- text size · Ctrl+O file · Ctrl+L address"))
        keys.setObjectName("muted")
        keys.setWordWrap(True)
        v.addSpacing(16)
        v.addWidget(keys)
        gs = QtWidgets.QHBoxLayout()
        gs.addWidget(self._btn(_("Getting started…"), self.show_setup, tip=_("What this computer has, and the buttons that put the rest in place.")))
        gs.addStretch(1)
        v.addLayout(gs)
        hc = QtWidgets.QHBoxLayout()
        hc.addStretch(1)
        hc.addWidget(card, 20)
        hc.addStretch(1)
        outer.addLayout(hc)
        outer.addStretch(40)
        home.setWidget(inner)
        self.home = home
        self.views.addWidget(home)

    # ---- getting started: a wizard as installers have them. On the left, the steps and where each
    # one is (ready, to do, optional, working, error); on the right, one step: what it is for, what
    # it will download and where, its state and the button that does it; under it, while something
    # works, a bar (with its percentage when it is known), what is being done, the time since the
    # start and the details as they come. The logic of each step (checks, installs, real tests) is
    # _fill_setup_rows's and fill_model_row's.
    SETUP_STEPS = ("intro", "edit", "transcribe", "toolkit", "model", "sound", "done")
    SETUP_WORK = ("edit", "transcribe", "toolkit", "model", "sound")
    SETUP_OPTIONAL = ("toolkit", "model", "sound")

    def _setup_titles(self):
        return {"intro": _("Welcome"), "edit": _("Editing"), "transcribe": _("Transcription"), "toolkit": _("Translation tools"),
                "model": _("Who translates"), "sound": _("Improved sound"), "done": _("Summary")}

    def _build_setup(self):
        page = QtWidgets.QWidget()
        page.setObjectName("setuppage")
        hl = QtWidgets.QHBoxLayout(page)
        hl.setContentsMargins(0, 0, 0, 0)
        hl.setSpacing(0)
        titles = self._setup_titles()

        # -- the steps, on the left
        side = QtWidgets.QFrame()
        side.setObjectName("setupside")
        fm_side = QtGui.QFontMetrics(QtGui.QFont(SANS_FAMILY, 11))
        side_w = max(255, min(320, max([fm_side.horizontalAdvance(t) for t in titles.values()] + [fm_side.horizontalAdvance(_("Close the getting started"))]) + 84))
        side.setFixedWidth(side_w)
        side.setStyleSheet(f"QFrame#setupside {{ background: {C_PANEL}; border-right: 1px solid {C_BORDER}; }}")
        sv = QtWidgets.QVBoxLayout(side)
        sv.setContentsMargins(18, 26, 18, 18)
        sv.setSpacing(4)
        head = QtWidgets.QLabel(_("Getting started"))
        head.setStyleSheet("font-size: 15pt; font-weight: 700;")
        sv.addWidget(head)
        sv.addSpacing(14)
        self.setup_side = {}
        for k in self.SETUP_STEPS:
            b = QtWidgets.QPushButton()
            b.setFlat(True)
            b.setCursor(QtCore.Qt.PointingHandCursor)
            b.setStyleSheet("QPushButton { text-align: left; padding: 7px 10px; border: none; border-radius: 8px; background: transparent; }"
                            f"QPushButton:hover {{ background: {C_PANEL2}; }}")
            b.clicked.connect(lambda _c, i=self.SETUP_STEPS.index(k): self.setup_go(i))
            sv.addWidget(b)
            self.setup_side[k] = b
        sv.addStretch(1)
        self.b_setup_quit = self._btn(_("Close the getting started"), self.leave_setup)
        sv.addWidget(self.b_setup_quit)
        hl.addWidget(side)

        # -- the step, on the right: scrolls if needed, the buttons of the way through stay at the bottom
        right = QtWidgets.QVBoxLayout()
        right.setContentsMargins(0, 0, 0, 0)
        right.setSpacing(0)
        scroll = QtWidgets.QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QtWidgets.QFrame.NoFrame)
        inner = QtWidgets.QWidget()
        iv = QtWidgets.QVBoxLayout(inner)
        iv.setContentsMargins(36, 30, 36, 24)
        card = QtWidgets.QWidget()
        card.setMaximumWidth(680)
        v = QtWidgets.QVBoxLayout(card)
        v.setContentsMargins(0, 0, 0, 0)
        v.setSpacing(14)
        self.setup_eyebrow = QtWidgets.QLabel("")
        self.setup_eyebrow.setObjectName("muted")
        v.addWidget(self.setup_eyebrow)
        self.setup_title = QtWidgets.QLabel("")
        self.setup_title.setObjectName("h1")
        v.addWidget(self.setup_title)
        self.setup_rows, self.setup_pages, self.setup_facts = {}, [], {}
        why = {
            "intro": _("Welcome! This assistant prepares the app in a few steps. Each one says what it is for and what it downloads, shows the progress, and checks that it works.") + "\n\n"
                     + _("To edit your videos, only the first two steps matter. The three next ones are optional: they translate, subtitle and improve the sound. For the translation we recommend Claude, with your Claude plan.") + "\n\n"
                     + _("You can skip a step and come back to it later: « Getting started… » on the home page."),
            "edit": _("The heart of the app: open a video or a recording, highlight the text to keep, produce the edit. It needs ffmpeg, which comes with the app."),
            "transcribe": _("Turns the speech into text, word by word with its timing: this text is what you edit. The model runs on this computer, nothing is sent anywhere. A larger model writes better but is slower and heavier."),
            "toolkit": _("Optional. The tools that translate the text, cut it into subtitles and improve the sound. If you only want to edit your videos, skip this step and the two after it."),
            "model": _("Optional. The translation is written by an artificial intelligence. Recommended: Claude, with your Claude plan (Pro or Max): the best translations, nothing more to pay. Without a plan: an API key paid by use, or Ollama, free and private but slow, for powerful computers only."),
            "sound": _("Optional. When the edit is produced, removes the background noise and the hum and levels the voice. Needs the translation tools of step 3."),
            "done": _("Here is where each step stands. What you skipped can be set up later: « Getting started… » on the home page, or Project ▾ › Getting started… while editing."),
        }
        for k in self.SETUP_STEPS:
            w = QtWidgets.QWidget()
            lv = QtWidgets.QVBoxLayout(w)
            lv.setContentsMargins(0, 0, 0, 0)
            lv.setSpacing(12)
            lead = QtWidgets.QLabel(why[k])
            lead.setObjectName("lead")
            lead.setWordWrap(True)
            lv.addWidget(lead)
            facts = QtWidgets.QLabel("")
            facts.setTextFormat(QtCore.Qt.RichText)
            facts.setWordWrap(True)
            facts.setObjectName("muted")
            facts.hide()
            lv.addWidget(facts)
            self.setup_facts[k] = facts
            if k in self.SETUP_WORK:
                self.setup_rows[k] = self._setup_row(lv)
            w.hide()
            v.addWidget(w)
            self.setup_pages.append(w)

        # -- what is running: bar, what is being done, the time, the details
        self.setup_progress = QtWidgets.QFrame()
        self.setup_progress.setObjectName("setuprow")
        pv = QtWidgets.QVBoxLayout(self.setup_progress)
        pv.setContentsMargins(14, 12, 14, 12)
        pv.setSpacing(8)
        top = QtWidgets.QHBoxLayout()
        self.setup_doing = QtWidgets.QLabel("")
        self.setup_doing.setWordWrap(True)
        top.addWidget(self.setup_doing, 1)
        self.setup_elapsed = QtWidgets.QLabel("")
        self.setup_elapsed.setObjectName("muted")
        top.addWidget(self.setup_elapsed)
        pv.addLayout(top)
        self.setup_bar = QtWidgets.QProgressBar()
        self.setup_bar.setRange(0, 0)
        self.setup_bar.setTextVisible(False)
        self.setup_bar.setFixedHeight(6)
        pv.addWidget(self.setup_bar)
        self.setup_wait = QtWidgets.QLabel("")
        self.setup_wait.setObjectName("muted")
        self.setup_wait.setWordWrap(True)
        pv.addWidget(self.setup_wait)
        dl = QtWidgets.QHBoxLayout()
        self.b_setup_details = QtWidgets.QPushButton(_("Show the details"))
        self.b_setup_details.setFlat(True)
        self.b_setup_details.setCursor(QtCore.Qt.PointingHandCursor)
        self.b_setup_details.setStyleSheet(f"QPushButton {{ color: {C_MUTED}; border: none; background: transparent; padding: 0; text-decoration: underline; }}")
        self.b_setup_details.clicked.connect(self._setup_toggle_log)
        dl.addWidget(self.b_setup_details)
        dl.addStretch(1)
        pv.addLayout(dl)
        self.setup_log = QtWidgets.QPlainTextEdit()
        self.setup_log.setReadOnly(True)
        self.setup_log.setMaximumBlockCount(400)
        self.setup_log.setFixedHeight(150)
        self.setup_log.setStyleSheet(f"font-family: Menlo, monospace; font-size: 9pt; background: {C_PANEL2}; border: 1px solid {C_BORDER}; border-radius: 6px;")
        self.setup_log.hide()
        pv.addWidget(self.setup_log)
        self.setup_progress.hide()
        v.addWidget(self.setup_progress)
        self.setup_clock = QtCore.QTimer(self)
        self.setup_clock.setInterval(1000)
        self.setup_clock.timeout.connect(self._setup_tick)
        self.setup_run = None   # what runs: {"key", "start", "kind": "check" | "job"}

        hc = QtWidgets.QHBoxLayout()
        hc.addWidget(card, 1)
        hc.addStretch(0)
        iv.addLayout(hc)
        iv.addStretch(1)
        scroll.setWidget(inner)
        right.addWidget(scroll, 1)

        # -- the way through
        foot = QtWidgets.QFrame()
        foot.setStyleSheet(f"QFrame {{ border-top: 1px solid {C_BORDER}; }} QPushButton {{ border-top: none; }}")
        nav = QtWidgets.QHBoxLayout(foot)
        nav.setContentsMargins(36, 12, 36, 12)
        self.b_setup_back = self._btn(_("Back"), lambda: self.setup_go(self.setup_index - 1))
        nav.addWidget(self.b_setup_back)
        self.b_setup_refresh = self._btn(_("Check again"), self.refresh_setup)
        nav.addWidget(self.b_setup_refresh)
        nav.addStretch(1)
        self.b_setup_skipall = self._btn(_("Skip the optional steps"), lambda: self.setup_go(self.SETUP_STEPS.index("done")))
        nav.addWidget(self.b_setup_skipall)
        self.b_setup_next = self._btn(_("Continue"), self._setup_next, kind="strong")
        nav.addWidget(self.b_setup_next)
        right.addWidget(foot)
        hl.addLayout(right, 1)

        self.setup = page
        self.views.addWidget(page)
        self.setup_index = 0
        self.setup_go(0)

    def _setup_row(self, lv):
        """A step's state: a coloured dot and a word (Ready, To do…), a sentence of detail, a row for
        a choice, a field when the step needs one, a row of buttons. Returns it as a namespace."""
        from types import SimpleNamespace
        box = QtWidgets.QFrame()
        box.setObjectName("setuprow")
        bv = QtWidgets.QVBoxLayout(box)
        bv.setContentsMargins(14, 12, 14, 12)
        bv.setSpacing(8)
        head_row = QtWidgets.QHBoxLayout()
        head_row.setSpacing(8)
        dot = QtWidgets.QLabel("●")
        head_row.addWidget(dot)
        head = QtWidgets.QLabel("")
        head.setStyleSheet("font-weight: 600;")
        head_row.addWidget(head, 1)
        bv.addLayout(head_row)
        detail = QtWidgets.QLabel("")
        detail.setWordWrap(True)
        detail.setStyleSheet("padding-bottom: 4px;")
        bv.addWidget(detail)
        choice = QtWidgets.QWidget()
        choice.setObjectName("plain")
        choice.setStyleSheet("QWidget#plain { background: transparent; }")
        ch = QtWidgets.QHBoxLayout(choice)
        ch.setContentsMargins(0, 0, 0, 0)
        choice.hide()
        bv.addWidget(choice)
        field = QtWidgets.QLineEdit()
        field.hide()
        bv.addWidget(field)
        buttons = QtWidgets.QWidget()
        buttons.setObjectName("plain")
        buttons.setStyleSheet("QWidget#plain { background: transparent; }")
        bh = QtWidgets.QHBoxLayout(buttons)
        bh.setContentsMargins(0, 0, 0, 0)
        bh.setSpacing(8)
        bh.addStretch(1)
        buttons.hide()
        bv.addWidget(buttons)
        lv.addWidget(box)
        row = SimpleNamespace(box=box, dot=dot, head=head, detail=detail, choice=choice, choice_layout=ch, field=field,
                              buttons=buttons, buttons_layout=bh, widgets=[], state="")
        words = {"ok": _("Ready"), "todo": _("To do"), "busy": _("Working…"), "off": _("Not possible yet"), "opt": _("Not set up"), "bad": _("Something went wrong")}

        def set_state(state, text):
            colour = {"ok": C_OK, "todo": C_ACCENT, "busy": C_ACCENT, "off": C_MUTED, "opt": C_MUTED, "bad": C_DANGER}[state]
            dot.setStyleSheet(f"color: {colour}; font-size: 14pt;")
            head.setText(words[state])
            head.setStyleSheet(f"font-weight: 600; color: {colour if state in ('ok', 'bad') else C_TEXT};")
            detail.setText(text.replace(_("Optional —") + " ", ""))
            row.state = state
            if hasattr(self, "setup_side"):
                self._setup_side_refresh()

        def set_buttons(items):
            for w in row.widgets:
                bh.removeWidget(w)
                w.hide()   # at once: deleteLater waits for the event loop
                w.deleteLater()
            row.widgets = []
            for k, (text, fn, strong) in enumerate(items):
                b = self._btn(text, fn, kind="strong" if strong else None)
                bh.insertWidget(k, b)
                row.widgets.append(b)
            buttons.setVisible(bool(items))
        row.set = set_state
        row.set_buttons = set_buttons
        return row

    def _setup_side_refresh(self):
        """The list of the steps: a mark and a word for where each one is, the current one lit."""
        titles = self._setup_titles()
        words = {"ok": _("Ready"), "todo": _("To do"), "busy": _("Working…"), "off": _("Not possible yet"), "opt": _("Optional"), "bad": _("Something went wrong")}
        cur = self.SETUP_STEPS[getattr(self, "setup_index", 0)]
        running = (self.setup_run or {}).get("key") if getattr(self, "setup_run", None) else None
        n = 0
        for k in self.SETUP_STEPS:
            b = self.setup_side[k]
            if k in self.SETUP_WORK:
                n += 1
                st = "busy" if k == running and self.setup_run.get("kind") == "job" and not self.setup_run.get("over") else self.setup_rows[k].state
                mark = {"ok": "✓", "bad": "!", "busy": "…"}.get(st, str(n))
                sub = words.get(st, "")
                if st == "opt" or (st in ("todo", "off") and k in self.SETUP_OPTIONAL):
                    sub = _("Optional")
                text = f"{mark}   {titles[k]}\n      {sub}" if sub else f"{mark}   {titles[k]}"
            else:
                text = ("•   " if k == "intro" else "★   ") + titles[k]
            b.setText(text)
            colour = C_OK if k in self.SETUP_WORK and self.setup_rows[k].state == "ok" else (C_TEXT if k == cur else C_MUTED)
            weight = "700" if k == cur else "400"
            bg = C_PANEL2 if k == cur else "transparent"
            b.setStyleSheet(f"QPushButton {{ text-align: left; padding: 7px 10px; border: none; border-radius: 8px; background: {bg}; color: {colour}; font-weight: {weight}; }}"
                            f"QPushButton:hover {{ background: {C_PANEL2}; }}")

    def setup_go(self, i):
        """Shows the step `i` and puts the buttons of the way through in order."""
        i = max(0, min(i, len(self.SETUP_STEPS) - 1))
        self.setup_index = i
        key = self.SETUP_STEPS[i]
        for k, w in enumerate(self.setup_pages):
            w.setVisible(k == i)
        titles = self._setup_titles()
        self.setup_title.setText(titles[key])
        if key in self.SETUP_WORK:
            n = self.SETUP_WORK.index(key) + 1
            self.setup_eyebrow.setText(_("Step %1 of %2", n, len(self.SETUP_WORK)) + (" · " + _("Optional") if key in self.SETUP_OPTIONAL else ""))
        else:
            self.setup_eyebrow.setText("")
        if key == "done":
            self._setup_summary()
        row = self.setup_rows.get(key)
        ready = row is not None and row.state == "ok"
        self.b_setup_back.setVisible(i > 0)
        self.b_setup_refresh.setVisible(row is not None)
        self.b_setup_skipall.setVisible(key in self.SETUP_OPTIONAL)
        if key == "intro":
            self.b_setup_next.setText(_("Begin"))
        elif key == "done":
            self.b_setup_next.setText(_("Start editing"))
        elif ready or row is None:
            self.b_setup_next.setText(_("Continue"))
        else:
            self.b_setup_next.setText(_("Skip this step"))
        strong = key in ("intro", "done") or ready
        self.b_setup_next.setProperty("kind", "strong" if strong else "")
        self.b_setup_next.style().unpolish(self.b_setup_next)
        self.b_setup_next.style().polish(self.b_setup_next)
        self._setup_side_refresh()
        self._setup_progress_refresh()

    def _setup_next(self):
        if self.SETUP_STEPS[self.setup_index] == "done":
            self.leave_setup()
        else:
            self.setup_go(self.setup_index + 1)

    def _setup_summary(self):
        titles = self._setup_titles()
        lines = []
        for k in self.SETUP_WORK:
            st = self.setup_rows[k].state
            if st == "ok":
                lines.append(f"<span style='color:{C_OK}'>✓</span>&nbsp; <b>{titles[k]}</b> — {_('Ready')}")
            else:
                lines.append(f"<span style='color:{C_MUTED}'>–</span>&nbsp; <b>{titles[k]}</b> — "
                             + (_("not set up (optional)") if k in self.SETUP_OPTIONAL else _("not ready")))
        self.setup_facts["done"].setText("<br>".join(lines))
        self.setup_facts["done"].show()

    def setup_set_facts(self, p):
        """What each step downloads and where it goes, from the check's results."""
        size = p.get("size", "")
        where = html.escape(DATA_DIR.replace(os.path.expanduser("~"), "~", 1))
        facts = {
            "edit": _("Download: nothing, ffmpeg comes with the app."),
            "transcribe": _("Download: the model « %1 », %2, once. Stored in: %3. Time: a few minutes, depending on the connection.", size, size_text(WHISPER_SIZES.get(size, "")), where),
            "toolkit": _("Download: a few MB, once. Stored in: %1.", where),
            "sound": _("Download: about 1 GB of sound tools, once. Time: 5 to 15 minutes."),
        }
        for k, text in facts.items():
            self.setup_facts[k].setText(text)
            self.setup_facts[k].show()

    # -- what runs
    def _setup_start(self, key, kind, what):
        self.setup_run = {"key": key, "kind": kind, "start": time.time()}
        self.setup_doing.setText(what)
        self.setup_bar.setRange(0, 0)
        if kind == "job":
            self.setup_log.clear()
        self._setup_log_line(what)
        self.setup_clock.start()
        self._setup_tick()
        self._setup_progress_refresh()
        self._setup_side_refresh()

    def _setup_stop(self, keep=False):
        """The end of what ran; with `keep` (a failure) its block stays, the details open, until
        something else runs."""
        self.setup_clock.stop()
        if keep and self.setup_run:
            self.setup_run["over"] = True
            self.setup_bar.setRange(0, 100)
            self.setup_bar.setValue(0)
            self.setup_log.show()
            self.b_setup_details.setText(_("Hide the details"))
        else:
            self.setup_run = None
        self._setup_progress_refresh()
        self._setup_side_refresh()

    def _setup_progress_refresh(self):
        """The block of what runs: shown while something runs; on another step than the one that
        works, it says which one works and that the others wait for it."""
        run = getattr(self, "setup_run", None)
        if not run:
            self.setup_progress.hide()
            return
        here = self.SETUP_STEPS[self.setup_index]
        if run.get("over") and run["key"] != here:
            self.setup_progress.hide()
            return
        self.setup_progress.show()
        title = self._setup_titles().get(run["key"], run["key"])
        if run["kind"] == "job" and run["key"] != here and not run.get("over"):
            self.setup_wait.setText(_("« %1 » is working. The other steps wait until it is done: one at a time, so that two downloads do not slow each other down.", title))
            self.setup_wait.show()
        else:
            self.setup_wait.hide()

    def _setup_tick(self):
        run = getattr(self, "setup_run", None)
        if not run or run.get("over"):
            return
        t = int(time.time() - run["start"])
        self.setup_elapsed.setText(_("Elapsed: %1", f"{t // 60} min {t % 60:02d} s" if t >= 60 else f"{t} s"))

    def _setup_log_line(self, text):
        """The details: each new message, the ones that only move a percentage replace their line."""
        doc = self.setup_log
        last = doc.document().lastBlock().text() if doc.document().blockCount() else ""
        def bare(t):
            return re.sub(r"[\d.,]+(\s*(min|s)\b)?", "", t)
        if last and bare(last[10:]) == bare(text):
            cur = doc.textCursor()
            cur.movePosition(QtGui.QTextCursor.End)
            cur.select(QtGui.QTextCursor.BlockUnderCursor)
            cur.removeSelectedText()
            doc.appendPlainText(time.strftime("%H:%M:%S  ") + text)
        elif text and text != last[10:]:
            doc.appendPlainText(time.strftime("%H:%M:%S  ") + text)

    def _setup_toggle_log(self):
        show = not self.setup_log.isVisible()
        self.setup_log.setVisible(show)
        self.b_setup_details.setText(_("Hide the details") if show else _("Show the details"))

    def setup_say(self, text):
        """A message of what runs: the line under the bar, the details, and the percentage when the
        message has one (« … 42 % »)."""
        if not self.setup_run or self.setup_run.get("over"):
            return
        self.setup_doing.setText(text)
        m = re.search(r"(\d{1,3})\s?%", text)
        if m:
            self.setup_bar.setRange(0, 100)
            self.setup_bar.setValue(min(100, int(m.group(1))))
        self._setup_log_line(text)

    def show_setup(self):
        if self.thread and not self.probing_setup:
            return
        if self.views.currentWidget() is not self.setup:
            self.setup_return = self.shop if (self.views.currentWidget() is self.shop and self.project is not None) else self.home
        self.stop_preview()
        self.player.pause()
        self.views.setCurrentWidget(self.setup)
        self.setup_jump = True
        self.refresh_setup()

    def setup_first_todo(self):
        """Where the getting started opens: the welcome the first time; then the first step of the
        edit not ready; else the first optional one not ready once the toolkit is there; else the summary."""
        if not self.cfg.get("welcomed"):
            return 0
        R = self.setup_rows
        for k in ("edit", "transcribe"):
            if R[k].state != "ok":
                return self.SETUP_STEPS.index(k)
        if R["toolkit"].state == "ok":
            for k in ("model", "sound"):
                if R[k].state != "ok":
                    return self.SETUP_STEPS.index(k)
        return self.SETUP_STEPS.index("done")

    def leave_setup(self):
        if self.setup_active is not None:
            return
        if self.probing_setup and self.thread is not None:
            self.probing_setup = False
            self._setup_stop()
            self.b_setup_refresh.setEnabled(True)
            if self.worker:
                for sig in (self.worker.done, self.worker.failed, self.worker.progress):
                    try:
                        sig.disconnect()
                    except TypeError:
                        pass
            self.thread.quit()
            if not self.thread.wait(1000):
                self._stale_probe = (self.thread, self.worker)
                self.thread.setParent(None)
            self.thread, self.worker = None, None
        self.cfg["welcomed"] = VERSION
        save_config(self.cfg)
        target = self.setup_return if (self.setup_return is self.shop and self.project is not None) else self.home
        self.views.setCurrentWidget(target)

    def refresh_setup(self):
        if self.thread or self.setup_active is not None:
            return
        for r in self.setup_rows.values():
            r.set("busy", _("Checking…"))
            r.set_buttons([])
        self.b_setup_refresh.setEnabled(False)
        titles = self._setup_titles()
        self._setup_start(self.SETUP_STEPS[self.setup_index], "check", _("Checking: %1", titles["edit"]))
        self.probing_setup = True

        def done(p):
            self.probing_setup = False
            self._setup_stop()
            self.setup_probe = p
            self.b_setup_refresh.setEnabled(True)
            self.fill_setup()
            self.setup_set_facts(p)
            if getattr(self, "setup_jump", False):
                self.setup_jump = False
                self.setup_go(self.setup_first_todo())
            else:
                self.setup_go(self.setup_index)

        def failed(msg):  # no step left on « Checking… »: each says the check failed, and why
            self.probing_setup = False
            self._setup_stop()
            self.b_setup_refresh.setEnabled(True)
            for r in self.setup_rows.values():
                r.set("bad", _("The check failed: %1", msg))
            self.setup_go(self.setup_index)
        self.run_in_background(lambda w: probe_setup(self.cfg, lambda key: w.progress.emit(-1.0, _("Checking: %1", titles[key]))), done, failed)

    def setup_job(self, key, fn, after=None):
        """Runs `fn(task, say)` in the background for the step `key`: its messages under the bar and
        in the details, a Stop button meanwhile; then checks everything again."""
        if self.thread or self.setup_active is not None:
            return
        row = self.setup_rows[key]
        self.setup_active = row
        task = {"cancelled": False, "proc": None}
        self.task = task
        for r in self.setup_rows.values():
            for b in r.widgets:
                b.setEnabled(False)
            r.choice.setEnabled(False)   # no other model or way chosen while it works
            r.field.setEnabled(False)
        self.b_setup_refresh.setEnabled(False)
        self.b_setup_quit.setEnabled(False)

        def unlock():
            for r in self.setup_rows.values():
                r.choice.setEnabled(True)
                r.field.setEnabled(True)

        def stop():
            task["cancelled"] = True
            _kill_proc(task.get("proc"))
        row.set_buttons([(_("Stop"), stop, False)])
        row.set("busy", _("Working: the progress is below."))
        self._setup_start(key, "job", _("Starting…"))

        def work(w):
            return fn(task, lambda text: w.progress.emit(-1.0, text))

        def done(result):
            self.task = None
            self.setup_active = None
            unlock()
            self.b_setup_quit.setEnabled(True)
            self._setup_stop()
            if after:
                after(result)
            self.refresh_setup()

        def failed(msg):
            self.task = None
            self.setup_active = None
            unlock()
            self.b_setup_quit.setEnabled(True)
            self.b_setup_refresh.setEnabled(True)
            if task["cancelled"]:   # Stop: not an error, the step is as it was (what was downloaded is kept)
                self._setup_stop()
                self.refresh_setup()
                return
            self._setup_log_line(msg or _("Cancelled."))
            self.setup_doing.setText(_("Stopped: %1", msg or _("Cancelled.")))
            self._setup_stop(keep=True)
            self.fill_setup()
            row.set("bad", (msg or _("Cancelled.")) + " " + _("What happened is in the details below. You can try again, or skip this step."))
            self.setup_go(self.setup_index)
        self.run_in_background(work, done, failed)

    def fill_setup(self):
        p = self.setup_probe
        if not p:
            return
        R = self.setup_rows
        self._fill_setup_rows(p, R)

    def _fill_setup_rows(self, p, R):
        # 1 · the edit
        if p["ffmpeg"]:
            R["edit"].set("ok", _("Ready: ffmpeg is here. Open a video or a recording, highlight, produce."))
            R["edit"].set_buttons([])
        else:
            R["edit"].set("todo", _("ffmpeg is missing. On Linux: sudo apt install ffmpeg, then « Check again »."))
            R["edit"].set_buttons([])
        # 1 · the transcription: the model chosen here is the one of the home page
        size = p["size"]
        tr = R["transcribe"]
        while tr.choice_layout.count():  # the widgets and the stretch of the last time
            w = tr.choice_layout.takeAt(0).widget()
            if w:
                w.deleteLater()
        lab = QtWidgets.QLabel(_("Model"))
        lab.setObjectName("muted")
        combo = QtWidgets.QComboBox()
        for m in MODELS:
            combo.addItem(f"{m} · {size_text(WHISPER_SIZES.get(m, ''))}" + (" · " + _("recommended") if m == MODEL_DEFAULT else ""), m)
        combo.setCurrentIndex(max(0, combo.findData(size)))
        combo.currentIndexChanged.connect(lambda i: self.setup_pick_whisper(combo.itemData(i)))
        tr.choice_layout.addWidget(lab)
        tr.choice_layout.addWidget(combo)
        tr.choice_layout.addStretch(1)
        tr.choice.show()
        note = " " + _("« %1 »: %2.", size, _(WHISPER_NOTES.get(size, "")))
        if not p["whisper"]:
            if getattr(sys, "frozen", False):
                R["transcribe"].set("bad", _("The transcription is missing from this build."))
                R["transcribe"].set_buttons([])
            else:
                R["transcribe"].set("todo", _("faster-whisper is not installed yet: the app installs it in a folder of its own (about 300 MB, once)."))
                R["transcribe"].set_buttons([(_("Install the transcription"), lambda: self.setup_job("transcribe", lambda t, say: install_whisper(say, lambda: t.get("cancelled"))), True)])
        elif not p["whisper_model"]:
            R["transcribe"].set("todo", _("The model « %1 » (%2) is downloaded at the first transcription, or now with the button below.", size, size_text(WHISPER_SIZES.get(size, ""))) + note)
            R["transcribe"].set_buttons([(_("Download the model now"), lambda: self.setup_job("transcribe", lambda t, say: (say(_("Downloading the model « %1 » (%2)…", size, size_text(WHISPER_SIZES.get(size, "")))), download_whisper_model(size, t, say))), True)])
        else:
            R["transcribe"].set("ok", _("Ready: the model « %1 » is here. When a video comes with its subtitle file, that file is used instead.", size) + note)
            R["transcribe"].set_buttons([])
        # 2 · the toolkit
        if p["toolkit"]:
            R["toolkit"].set("ok", _("Found: %1", p["toolkit"]))
            R["toolkit"].set_buttons([])
        else:
            R["toolkit"].set("opt", _("Not on this computer yet. The app downloads them for you: a few MB, about a minute."))
            R["toolkit"].set_buttons([(_("Install"), lambda: self.setup_job("toolkit", lambda t, say: install_toolkit(say, t)), True)])
        self.fill_model_row()
        # 3 · the sound
        def install_sound(t, say, with_toolkit=False):
            if with_toolkit:
                install_toolkit(say, t)
            ensure_ffmpeg_tools(say, t)
            return prepare_toolkit_python(TOOLKIT_PACKAGES["sound"], say, t)
        if not p["toolkit"]:
            R["sound"].set("opt", _("Needs the translation tools first (step 3). This button installs both."))
            R["sound"].set_buttons([(_("Install the tools and the sound"), lambda: self.setup_job("sound", lambda t, say: install_sound(t, say, True)), True)])
        elif p["sound_ready"] and p["ffmpeg_named"]:
            R["sound"].set("ok", _("Ready: the sound tools are here. « Sound: improved », when you produce an edit, uses them."))
            R["sound"].set_buttons([])
        else:
            R["sound"].set("opt", _("The sound tools (about 1 GB) are installed the first time they are used, or now:")
                           + " " + _("Speed: about the length of the edit on a processor, much less with a graphics card; the length and the picture do not change."))
            R["sound"].set_buttons([(_("Install now"), lambda: self.setup_job("sound", install_sound), True)])

    def fill_model_row(self):
        """Step 2, the model: three ways, the one chosen in the settings; the buttons of that way."""
        p, row = self.setup_probe, self.setup_rows["model"]
        llm = self.cfg.get("llm") or "claude_code"
        # the three ways, as a segmented control, the recommended one first
        while row.choice_layout.count():  # the widgets and the stretch of the last time
            w = row.choice_layout.takeAt(0).widget()
            if w:
                w.deleteLater()
        buttons, kinds = [], ("claude_code", "claude", "local")
        for kind, text in zip(kinds, (_("Claude plan · recommended"), _("Claude API key"), _("Ollama, local"))):
            b = QtWidgets.QPushButton(text)
            b.clicked.connect(lambda _c, k=kind: self.setup_choose(k))
            buttons.append(b)
        row.choice_layout.addWidget(self._segment(buttons))
        for kind, b in zip(kinds, buttons):
            b.setChecked(kind == llm)
        row.choice_layout.addStretch(1)
        row.choice.show()
        row.field.hide()
        url = OLLAMA_URL
        ways = " " + _("Claude writes the best translations: with your plan nothing more to pay, with an API key each translation is paid. Ollama keeps everything on this computer, but it is slower and its translations rougher.")
        self.setup_facts["model"].setText({
            "claude_code": _("Download: Claude Code, about 200 MB, once. Needs a Claude plan (Pro or Max). The text to translate is sent to Anthropic."),
            "claude": _("Download: nothing. Needs an API key from Anthropic, paid by use. The text to translate is sent to Anthropic."),
            "local": _("Download: the Ollama app, then a model of 5 to 20 GB. Everything stays on this computer; needs a powerful one (16 GB of memory or more)."),
        }.get(llm, ""))
        self.setup_facts["model"].show()
        if llm == "local":
            wanted = self.cfg.get("ollama_model") or (p["recommended"][0] if p["recommended"] else LLM_LOCAL_MODEL)
            have = wanted in p["ollama_models"] or wanted + ":latest" in p["ollama_models"]
            gb = f"{p['ram'] / 1024:.0f}"
            if not p["ollama_bin"] and not p["ollama_up"]:
                row.set("opt", _("Optional —") + " " + _("Ollama runs the model on this computer. It is not installed: get it from ollama.com (the app on a Mac, one command on Linux), open it, then « Check again »."))
                row.set_buttons([(_("Get Ollama"), lambda: QtGui.QDesktopServices.openUrl(QtCore.QUrl(OLLAMA_DOWNLOAD)), True)])
            elif not p["ollama_up"]:
                row.set("opt", _("Optional —") + " " + _("Ollama is installed but not running."))
                row.set_buttons([(_("Start Ollama"), lambda: self.setup_job("model", lambda t, say: ollama_start(p["ollama_bin"])), True)])
            elif not have:
                if p["recommended"] is None and not self.cfg.get("ollama_model"):
                    row.set("opt", _("Optional —") + " " + _("Ollama answers, but this computer (%1 GB of memory) is too small for a model of the toolkit's family: choose Claude.", gb))
                    row.set_buttons([])
                else:
                    size = next((s for m, _n, s in MODEL_LADDER if m == wanted), None)
                    row.set("opt", _("Optional —") + " " + _("Ollama answers. This computer (%1 GB of memory) can carry « %2 »%3; the download happens once.", gb, wanted, f" ({size} GB)" if size else "")
                            + (" " + _("« %1 »: %2.", wanted, _(LOCAL_NOTES[wanted])) if wanted in LOCAL_NOTES else "") + ways)

                    def pull(t, say, m=wanted):
                        ollama_pull(url, m, say, t)
                        return m
                    row.set_buttons([(_("Download %1", wanted), lambda: self.setup_job("model", pull, lambda m: self.cfg.update(ollama_model=m)), True)])
            elif self.setup_ok.get("ollama") == wanted:
                row.set("ok", _("Ready: Ollama answers and « %1 » replied to a test.", wanted))
                row.set_buttons([])
            else:
                row.set("opt", _("Optional —") + " " + _("Ollama answers and « %1 » is here. One test to be sure:", wanted)
                        + (" " + _("« %1 »: %2.", wanted, _(LOCAL_NOTES[wanted])) if wanted in LOCAL_NOTES else "") + ways)

                def test(t, say, m=wanted):
                    say(_("Asking « %1 »…", m))
                    ok, msg = ollama_test(url, m)
                    if not ok:
                        raise RuntimeError(msg)
                    return m
                row.set_buttons([(_("Test"), lambda: self.memory_ok(ollama_need_mb(url, wanted)) and self.setup_job("model", test, lambda m: self.setup_ok.update(ollama=m) or self.cfg.update(ollama_model=m)), True)])
        elif llm == "claude_code":
            exe, auth = p["claude"], p.get("claude_auth")

            def connect(t, say, e=exe):
                if not e:
                    say(_("Installing Claude Code (about 200 MB, once)…"))
                    e = install_claude(say, t)
                if claude_signed_in(e):
                    return e
                return claude_sign_in(e, say, t)

            def connected(e):
                self.setup_ok["claude_code"] = e

            def sign_in():
                if not open_terminal(exe):
                    row.set("bad", _("No terminal was found: open one yourself, type claude, then /login."))
            if not exe:
                row.set("opt", _("Recommended if you have a Claude plan (Pro or Max): the best translations, nothing more to pay. One button: the app installs Claude Code (about 200 MB), then your browser opens on claude.ai so that you sign in to your account."))
                row.set_buttons([(_("Install and sign in"), lambda: self.setup_job("model", connect, connected), True)])
            elif auth or self.setup_ok.get("claude_code") == exe:
                row.set("ok", _("Ready: signed in to your Claude account. The translations are written by Claude, on your plan."))
                row.set_buttons([])
            elif auth is False:
                row.set("opt", _("Claude Code is installed. One thing left: sign in to your Claude account. Your browser opens on claude.ai; accept there, then come back here."))
                row.set_buttons([(_("Sign in to Claude"), lambda: self.setup_job("model", connect, connected), True),
                                 (_("Sign in with the Terminal"), sign_in, False)])
            else:   # a Claude Code too old to say whether it is signed in: the terminal, then a test
                row.set("opt", _("Optional —") + " " + _("Claude Code found: %1. Sign in once with your Claude account (a terminal opens: type /login and follow the browser), then test.", exe))

                def test(t, say, e=exe):
                    say(_("Asking Claude Code…"))
                    ok, msg = claude_test(e)
                    if not ok:
                        raise RuntimeError(msg)
                    return e
                row.set_buttons([(_("Sign in"), sign_in, False), (_("Test"), lambda: self.setup_job("model", test, connected), True)])
        else:
            row.field.setEchoMode(QtWidgets.QLineEdit.Password)
            row.field.setPlaceholderText("sk-ant-…")
            row.field.setText(self.cfg.get("anthropic_key") or os.environ.get("ANTHROPIC_API_KEY") or "")
            row.field.show()
            key = row.field.text().strip()
            if key and self.setup_ok.get("claude") == key:
                row.set("ok", _("Ready: the key is accepted by Anthropic."))
            else:
                row.set("opt", _("Optional —") + " " + _("A key from console.anthropic.com (API Keys › Create Key), paid by the call; the text goes to Anthropic. Paste it, then test.") + ways)

            def test(t, say):
                k = row.field.text().strip()
                if not k:
                    raise RuntimeError(_("Give an Anthropic API key."))
                say(_("Asking Anthropic…"))
                ok, msg = anthropic_key_test(k)
                if not ok:
                    raise RuntimeError(msg)
                return k

            def keep(k):
                self.cfg["anthropic_key"] = k
                self.setup_ok["claude"] = k
                save_config(self.cfg)
            row.set_buttons([(_("Test the key"), lambda: self.setup_job("model", test, keep), True)])

    def setup_pick_whisper(self, size):
        """The transcription model chosen on the getting-started page: the setting of the home page."""
        if not size or size == self.cfg.get("model"):
            return
        self.cfg["model"] = size
        save_config(self.cfg)
        self.h_model.setCurrentText(size)
        self.setup_probe["size"], self.setup_probe["whisper_model"] = size, whisper_model_present(size)
        self.fill_setup()

    def setup_choose(self, kind):
        self.cfg["llm"], self.cfg["llm_chosen"] = kind, True
        save_config(self.cfg)
        self.fill_model_row()

    def _build_workshop(self):
        shop = QtWidgets.QWidget()
        outer = QtWidgets.QVBoxLayout(shop)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)

        # the bar (two rows so the file name and all six-language buttons always fit cleanly)
        bar = QtWidgets.QWidget()
        bar.setObjectName("bar")
        bar_v = QtWidgets.QVBoxLayout(bar)
        bar_v.setContentsMargins(16, 8, 16, 8)
        bar_v.setSpacing(6)
        top_h = QtWidgets.QHBoxLayout()
        top_h.setSpacing(10)
        tbox = QtWidgets.QVBoxLayout()
        tbox.setSpacing(0)
        self.a_name = QtWidgets.QLabel("")
        self.a_name.setObjectName("name")
        self.a_name.setTextFormat(QtCore.Qt.PlainText)
        self.a_name.setSizePolicy(QtWidgets.QSizePolicy.Ignored, QtWidgets.QSizePolicy.Preferred)
        self.a_detail = QtWidgets.QLabel("")
        self.a_detail.setObjectName("muted")
        self.a_detail.setTextFormat(QtCore.Qt.PlainText)
        tbox.addWidget(self.a_name)
        tbox.addWidget(self.a_detail)
        top_h.addLayout(tbox, 1)
        # the original and the translated texts: one button each, when there is a translation
        self.lang_box = QtWidgets.QWidget()
        lb = QtWidgets.QHBoxLayout(self.lang_box)
        lb.setContentsMargins(0, 0, 0, 0)
        lb.setSpacing(0)
        self.lang_box.hide()
        top_h.addWidget(self.lang_box)
        self.b_read = self._btn(_("Read"), None, tip="Ctrl+R")
        self.b_read.setCheckable(True)
        self.b_read.clicked.connect(lambda c: self.set_reading(c))
        top_h.addWidget(self.b_read)
        self.b_subs = self._btn(_("Subtitles"), None, tip="Ctrl+U")
        self.b_subs.setCheckable(True)
        self.b_subs.clicked.connect(lambda c: self.set_subtitles(c))
        top_h.addWidget(self.b_subs)
        self.b_text = QtWidgets.QToolButton()
        self.b_text.setText(_("Text") + " ▾")
        self.b_text.setPopupMode(QtWidgets.QToolButton.InstantPopup)
        self.b_text.setCursor(QtCore.Qt.PointingHandCursor)
        menu = QtWidgets.QMenu(self.b_text)
        menu.addAction(_("Save the text…"), self.save_text)
        menu.addAction(_("copy the text"), self.copy_text)
        menu.addAction(_("Save the subtitles…"), self.save_srt)
        menu.addSeparator()
        self._menu_action(menu, _("Translate…"), self.ask_translate, "Ctrl+T")
        menu.addSeparator()
        menu.addAction(_("Open subtitles…"), self.ask_srt)
        menu.addAction(_("Transcribe again…"), self.ask_transcribe)
        self.b_text.setMenu(menu)
        top_h.addWidget(self.b_text)
        self.b_project = QtWidgets.QToolButton()
        self.b_project.setText(_("Project") + " ▾")
        self.b_project.setPopupMode(QtWidgets.QToolButton.InstantPopup)
        self.b_project.setCursor(QtCore.Qt.PointingHandCursor)
        pm = QtWidgets.QMenu(self.b_project)
        self._menu_action(pm, _("Save the project…"), lambda: self.save_project(ask=False), "Ctrl+Shift+S")
        self._menu_action(pm, _("Save the project as…"), lambda: self.save_project(ask=True))
        self._menu_action(pm, _("Open a project…"), self.ask_project, "Ctrl+Shift+O")
        pm.addSeparator()
        self._menu_action(pm, _("Getting started…"), self.show_setup)
        self.b_project.setMenu(pm)
        top_h.addWidget(self.b_project)
        top_h.addWidget(self._btn(_("Another file"), self.show_home))
        bar_v.addLayout(top_h)

        tools_h = QtWidgets.QHBoxLayout()
        tools_h.setSpacing(10)
        lab = QtWidgets.QLabel(_("I highlight"))
        lab.setObjectName("muted")
        tools_h.addWidget(lab)
        self.b_keep = self._btn(_("what I keep"), lambda: self.set_mode("keep"), tip=_("I highlight what I keep"))
        self.b_cut = self._btn(_("what I cut"), lambda: self.set_mode("cut"), kind="cut", tip=_("I highlight what I cut"))
        self.b_keep.setChecked(True)
        tools_h.addWidget(self._segment([self.b_keep, self.b_cut]))
        self.b_highlight = self._btn(_("Highlighter"), lambda: self.choose_tool("highlight"), tip="S")
        self.b_strike = self._btn(_("Strike out"), lambda: self.choose_tool("strike"), kind="cut",
                                  tip=_("Strikes out a word or a passage inside what you keep") + " (X)")
        self.b_erase = self._btn(_("Eraser"), lambda: self.choose_tool("erase"), kind="erase", tip="G")
        self.b_highlight.setChecked(True)
        tools_h.addWidget(self._segment([self.b_highlight, self.b_strike, self.b_erase]))
        self.b_undo = self._btn(_("Undo"), self.undo, tip="Ctrl+Z")
        self.b_redo = self._btn(_("Redo"), self.redo, tip="Ctrl+Y")
        tools_h.addWidget(self.b_undo)
        tools_h.addWidget(self.b_redo)
        tools_h.addStretch(1)
        bar_v.addLayout(tools_h)
        outer.addWidget(bar)

        split = QtWidgets.QSplitter(QtCore.Qt.Horizontal)
        split.setChildrenCollapsible(False)
        outer.addWidget(split, 1)

        # the side column
        side = QtWidgets.QWidget()
        side.setObjectName("side")
        sv = QtWidgets.QVBoxLayout(side)
        sv.setContentsMargins(0, 0, 0, 0)
        sv.setSpacing(0)
        self.video = QVideoWidget()
        self.video.setMinimumHeight(140)
        self.video.setSizePolicy(QtWidgets.QSizePolicy.Expanding, QtWidgets.QSizePolicy.Expanding)
        self.screen = QtWidgets.QWidget()
        self.screen.setObjectName("screen")
        sl = QtWidgets.QVBoxLayout(self.screen)
        sl.setContentsMargins(0, 0, 0, 0)
        sl.addWidget(self.video)
        self.overlay = QtWidgets.QLabel(self.screen)
        self.overlay.setObjectName("overlay")
        self.overlay.setTextFormat(QtCore.Qt.PlainText)
        self.overlay.setAlignment(QtCore.Qt.AlignCenter)
        self.overlay.setWordWrap(True)
        self.overlay.setAttribute(QtCore.Qt.WA_TransparentForMouseEvents)
        self.overlay.hide()
        self.screen.installEventFilter(self)
        sv.addWidget(self.screen, 3)
        self.controls = QtWidgets.QWidget()
        self.controls.setObjectName("controls")
        ctl = QtWidgets.QHBoxLayout(self.controls)
        ctl.setContentsMargins(12, 8, 12, 8)
        ctl.setSpacing(6)
        self.b_back = self._btn("−5", lambda: self.go(self.player.position() / 1000.0 - 5, None), kind="glyph")
        self.b_play = self._btn("▶", self.toggle_play, kind="glyph")
        self.b_fwd = self._btn("+10", lambda: self.go(self.player.position() / 1000.0 + 10, None), kind="glyph")
        self.slider = QtWidgets.QSlider(QtCore.Qt.Horizontal)
        self.slider.sliderMoved.connect(lambda v: self.go(v / 1000.0, None))
        self.time_label = QtWidgets.QLabel("0:00 / 0:00")
        self.time_label.setObjectName("mono")
        self.speed = QtWidgets.QComboBox()
        for r in (0.8, 1.0, 1.25, 1.5, 2.0):
            self.speed.addItem(f"{r:g}×", r)
        self.speed.setCurrentIndex(1)
        self.speed.currentIndexChanged.connect(lambda _i: self.player.setPlaybackRate(float(self.speed.currentData())))
        for w in (self.b_back, self.b_play, self.b_fwd):
            ctl.addWidget(w)
        ctl.addWidget(self.slider, 1)
        ctl.addWidget(self.time_label)
        ctl.addWidget(self.speed)
        sv.addWidget(self.controls)

        bilan = QtWidgets.QWidget()
        bilan.setObjectName("bilan")
        bv = QtWidgets.QVBoxLayout(bilan)
        bv.setContentsMargins(16, 12, 16, 10)
        bv.setSpacing(2)
        self.l_big = QtWidgets.QLabel(_("Nothing highlighted"))
        self.l_big.setObjectName("big")
        self.l_small = QtWidgets.QLabel("")
        self.l_small.setObjectName("muted")
        bv.addWidget(self.l_big)
        bv.addWidget(self.l_small)
        br = QtWidgets.QHBoxLayout()
        br.setContentsMargins(0, 8, 0, 0)
        br.setSpacing(8)
        self.b_preview = self._btn(_("▶ Watch the edit"), self.toggle_preview)
        self.b_clear = self._btn(_("Clear all"), lambda: self.page.clear_all())
        self.b_silences = self._btn(_("Strike the silence"), lambda: self.page.strike_silences())
        self.b_silences.hide()
        br.addWidget(self.b_preview)
        br.addWidget(self.b_clear)
        br.addWidget(self.b_silences)
        br.addStretch(1)
        bv.addLayout(br)
        sv.addWidget(bilan)

        self.passages = Passages()
        self.passages.dropped.connect(self.drop_passage)
        self.passages.chosen.connect(self.go_passage)
        self.hint = QtWidgets.QLabel("")
        self.hint.setObjectName("hint")
        self.hint.setWordWrap(True)
        self.hint.setAlignment(QtCore.Qt.AlignTop)
        self.list_stack = QtWidgets.QStackedWidget()
        self.list_stack.addWidget(self.hint)
        self.list_stack.addWidget(self.passages)
        sv.addWidget(self.list_stack, 4)

        prod = QtWidgets.QWidget()
        prod.setObjectName("production")
        pv = QtWidgets.QVBoxLayout(prod)
        pv.setContentsMargins(16, 12, 16, 12)
        pv.setSpacing(8)
        self.settings = QtWidgets.QWidget()
        self.settings.setObjectName("settings")
        g = QtWidgets.QGridLayout(self.settings)
        g.setContentsMargins(0, 0, 0, 0)
        g.setHorizontalSpacing(10)
        g.setVerticalSpacing(4)
        lab = QtWidgets.QLabel(_("Produce"))
        lab.setObjectName("label")
        g.addWidget(lab, 0, 0)
        self.format = QtWidgets.QComboBox()
        g.addWidget(self.format, 1, 0, 1, 2)
        # the joins between two passages kept apart: the only joins with a choice (what is removed
        # is always a straight cut); shown in the keep mode once there are two passages
        self.between_box = QtWidgets.QWidget()
        self.between_box.setObjectName("between")
        bb = QtWidgets.QVBoxLayout(self.between_box)
        bb.setContentsMargins(0, 4, 0, 0)
        bb.setSpacing(4)
        lab = QtWidgets.QLabel(_("Between two kept passages"))
        lab.setObjectName("label")
        lab.setToolTip(_("What is removed (struck out or cut) always stays a straight cut."))
        bb.addWidget(lab)
        self.b_straight = self._btn(_("Straight cut"), lambda: self.set_between("straight"))
        self.b_black = self._btn(_("Fade to black"), lambda: self.set_between("fade"))
        seg = self._segment([self.b_straight, self.b_black])
        seg.setToolTip(lab.toolTip())
        row = QtWidgets.QHBoxLayout()
        row.addWidget(seg)
        row.addStretch(1)
        bb.addLayout(row)
        self.between = "fade" if self.cfg.get("between") == "fade" else "straight"
        self.b_straight.setChecked(self.between == "straight")
        self.b_black.setChecked(self.between == "fade")
        self.between_box.hide()
        g.addWidget(self.between_box, 2, 0, 1, 2)
        self.l_frame = QtWidgets.QLabel(_("Picture"))
        self.l_frame.setObjectName("label")
        g.addWidget(self.l_frame, 3, 0)
        self.frame = QtWidgets.QComboBox()
        self.frame.addItem(_("As it is"), "as_is")
        self.frame.addItem(_("Square (1:1), centred"), "square")
        self.frame.setCurrentIndex(max(0, self.frame.findData(self.cfg.get("frame", "as_is"))))
        self.frame.currentIndexChanged.connect(lambda _i: self.remember_output())
        g.addWidget(self.frame, 4, 0)
        lab = QtWidgets.QLabel(_("Sound"))
        lab.setObjectName("label")
        g.addWidget(lab, 3, 1)
        self.sound = QtWidgets.QComboBox()
        self.sound.addItem(_("As it is"), "as_is")
        self.sound.addItem(_("Improved: background noise, level"), "finish")
        self.sound.setCurrentIndex(max(0, self.sound.findData(self.cfg.get("sound", "as_is"))))
        self.sound.currentIndexChanged.connect(lambda _i: self.remember_output())
        self.sound.setToolTip(_("finaliser.py of the traduction toolkit: mains hum and a steady background noise removed when there are some, the level brought to the norm. The length does not change."))
        g.addWidget(self.sound, 4, 1)
        self.format.currentIndexChanged.connect(lambda _i: self.refresh_frame_option())
        self.l_subs = QtWidgets.QLabel(_("Subtitles"))
        self.l_subs.setObjectName("label")
        g.addWidget(self.l_subs, 5, 0, 1, 2)
        self.subs = QtWidgets.QComboBox()
        self.subs.currentIndexChanged.connect(lambda _i: self.remember_output())
        g.addWidget(self.subs, 6, 0)
        self.caption_style = QtWidgets.QComboBox()
        self.caption_style.addItem(_("Two lines at the bottom"), "subtitles")
        self.caption_style.addItem(_("Instagram-like captions"), "captions")
        self.caption_style.setCurrentIndex(max(0, self.caption_style.findData(self.cfg.get("caption_style", "subtitles"))))
        self.caption_style.setToolTip(_("A few big words at a time, centred near the bottom of the picture (higher on a vertical one), the spoken word in yellow: the style of the short videos."))
        self.caption_style.currentIndexChanged.connect(lambda _i: self.remember_output())
        g.addWidget(self.caption_style, 6, 1)
        self.srt_files = QtWidgets.QCheckBox(_("Subtitle files beside the edit (.srt)"))
        self.srt_files.setChecked(bool(self.cfg.get("srt_files", False)))
        self.srt_files.toggled.connect(lambda _c: self.remember_output())
        g.addWidget(self.srt_files, 7, 0, 1, 2)
        self.b_produce = self._btn(_("Produce the edit"), self.produce_or_stop, kind="strong", tip="Ctrl+E")
        g.addWidget(self.b_produce, 8, 0, 1, 2)
        pv.addWidget(self.settings)
        self.following = QtWidgets.QWidget()
        self.following.setObjectName("following")
        fv = QtWidgets.QVBoxLayout(self.following)
        fv.setContentsMargins(0, 0, 0, 0)
        fv.setSpacing(6)
        self.progress = QtWidgets.QProgressBar()
        self.progress.setRange(0, 1000)
        self.progress.setTextVisible(False)
        self.progress.setFixedHeight(6)
        fv.addWidget(self.progress)
        fr = QtWidgets.QHBoxLayout()
        self.f_text = QtWidgets.QLabel("")
        self.f_text.setObjectName("muted")
        self.f_text.setTextFormat(QtCore.Qt.PlainText)
        self.f_text.setWordWrap(True)
        fr.addWidget(self.f_text, 1)
        fr.addWidget(self._btn(_("Stop"), self.produce_or_stop, kind="danger"))
        fv.addLayout(fr)
        self.following.hide()
        pv.addWidget(self.following)
        self.finished = QtWidgets.QWidget()
        self.finished.setObjectName("finished")
        dv = QtWidgets.QVBoxLayout(self.finished)
        dv.setContentsMargins(0, 0, 0, 0)
        dv.setSpacing(4)
        self.fin_detail = QtWidgets.QLabel("")
        self.fin_detail.setTextFormat(QtCore.Qt.RichText)
        self.fin_path = QtWidgets.QLabel("")
        self.fin_path.setObjectName("path")
        self.fin_path.setWordWrap(True)
        self.fin_logs = QtWidgets.QLabel(_("Beside it: the log of the cuts (.txt) and the edit list (.edl)."))
        self.fin_logs.setObjectName("muted")
        self.fin_logs.setWordWrap(True)
        self.fin_sound = QtWidgets.QLabel("")
        self.fin_sound.setObjectName("muted")
        self.fin_sound.setWordWrap(True)
        self.fin_sound.hide()
        dv.addWidget(self.fin_detail)
        dv.addWidget(self.fin_path)
        dv.addWidget(self.fin_sound)
        dv.addWidget(self.fin_logs)
        dr = QtWidgets.QHBoxLayout()
        dr.setContentsMargins(0, 6, 0, 0)
        dr.setSpacing(8)
        self.b_watch = self._btn(_("Watch"), lambda: QtGui.QDesktopServices.openUrl(QtCore.QUrl.fromLocalFile(self.last_out)), kind="strong")
        dr.addWidget(self.b_watch)
        dr.addWidget(self._btn(_("Open the folder"), lambda: QtGui.QDesktopServices.openUrl(QtCore.QUrl.fromLocalFile(str(Path(self.last_out).parent)))))
        dr.addWidget(self._btn(_("Close"), lambda: self.show_production("settings")))
        dr.addStretch(1)
        dv.addLayout(dr)
        self.finished.hide()
        pv.addWidget(self.finished)
        self.fail = QtWidgets.QLabel("")
        self.fail.setObjectName("danger")
        self.fail.setTextFormat(QtCore.Qt.PlainText)
        self.fail.setWordWrap(True)
        self.fail.hide()
        pv.addWidget(self.fail)
        self.status = QtWidgets.QLabel("")
        self.status.setObjectName("muted")
        self.status.setTextFormat(QtCore.Qt.PlainText)
        self.status.setWordWrap(True)
        self.status.hide()
        pv.addWidget(self.status)
        sv.addWidget(prod)
        self.side = side
        self.sv = sv
        split.addWidget(side)

        # the page, and the waiting view that takes its place while the text is made
        self.page = Page(self)
        self.page.changed.connect(self.on_selection)
        self.page.seek.connect(lambda t: self.go(t, True))
        right = QtWidgets.QWidget()
        right.setObjectName("paper")
        rv = QtWidgets.QVBoxLayout(right)
        rv.setContentsMargins(0, 0, 0, 0)
        rv.setSpacing(0)
        self.page_stack = QtWidgets.QStackedWidget()
        self.page_box = QtWidgets.QWidget()
        pbv = QtWidgets.QVBoxLayout(self.page_box)
        pbv.setContentsMargins(0, 0, 0, 0)
        pbv.setSpacing(0)
        pbv.addWidget(self._build_ads_bar())
        pbv.addWidget(self.page, 1)
        self.page_stack.addWidget(self.page_box)
        self.editor = CueEditor(self)
        self.editor.changed.connect(self.on_cues_changed)
        self.editor.seek.connect(lambda t: self.go(t, None))
        self.editor.recut.connect(self.recut_cues)
        self.editor.shorten.connect(self.ask_shorten)
        self.page_stack.addWidget(self.editor)
        patience = QtWidgets.QWidget()
        patience.setObjectName("paper")
        pl = QtWidgets.QVBoxLayout(patience)
        pl.setContentsMargins(28, 0, 28, 0)
        pl.addStretch(16)
        self.p_msg = QtWidgets.QLabel("")
        self.p_msg.setObjectName("patience")
        self.p_msg.setTextFormat(QtCore.Qt.PlainText)
        self.p_msg.setAlignment(QtCore.Qt.AlignCenter)
        self.p_msg.setWordWrap(True)
        pl.addWidget(self.p_msg)
        self.p_gauge = QtWidgets.QProgressBar()
        self.p_gauge.setRange(0, 1000)
        self.p_gauge.setTextVisible(False)
        self.p_gauge.setFixedHeight(6)
        self.p_gauge.setMaximumWidth(420)
        pl.addWidget(self.p_gauge, 0, QtCore.Qt.AlignHCenter)
        self.p_detail = QtWidgets.QLabel("")
        self.p_detail.setObjectName("patienceDetail")
        self.p_detail.setTextFormat(QtCore.Qt.PlainText)
        self.p_detail.setAlignment(QtCore.Qt.AlignCenter)
        self.p_detail.setWordWrap(True)
        pl.addWidget(self.p_detail)
        self.p_retry = QtWidgets.QWidget()
        rv_retry = QtWidgets.QVBoxLayout(self.p_retry)
        rv_retry.setContentsMargins(0, 18, 0, 0)
        rv_retry.setSpacing(10)
        rr1 = QtWidgets.QHBoxLayout()
        rr1.setSpacing(8)
        rr1.addStretch(1)
        self.p_lang = QtWidgets.QComboBox()
        for code, name in LANGUAGES:
            self.p_lang.addItem(_("recognised automatically") if not code else name, code)
        self.p_model = QtWidgets.QComboBox()
        self.p_model.addItems(MODELS)
        lab_pl = QtWidgets.QLabel(_("Spoken language"))
        lab_pl.setStyleSheet(f"color: {INK2};")
        rr1.addWidget(lab_pl)
        rr1.addWidget(self.p_lang)
        lab_pm = QtWidgets.QLabel(_("model"))
        lab_pm.setStyleSheet(f"color: {INK2};")
        rr1.addWidget(lab_pm)
        rr1.addWidget(self.p_model)
        rr1.addStretch(1)
        rv_retry.addLayout(rr1)
        rr2 = QtWidgets.QHBoxLayout()
        rr2.setSpacing(8)
        rr2.addStretch(1)
        again = self._btn(_("Start the transcription again · language: %1", spoken_name("")), self.retry_transcription, kind="paper")
        self.p_lang.currentIndexChanged.connect(
            lambda _i: again.setText(_("Start the transcription again · language: %1", spoken_name(self.p_lang.currentData()))))
        rr2.addWidget(again)
        rr2.addStretch(1)
        rv_retry.addLayout(rr2)
        rr3 = QtWidgets.QHBoxLayout()
        rr3.addStretch(1)
        rr3.addWidget(self._btn(_("Open subtitles…"), self.ask_srt, kind="paper"))
        rr3.addStretch(1)
        rv_retry.addLayout(rr3)
        self.p_retry.hide()
        pl.addWidget(self.p_retry)
        self.p_cancel = QtWidgets.QWidget()
        cr = QtWidgets.QHBoxLayout(self.p_cancel)
        cr.setContentsMargins(0, 18, 0, 0)
        cr.addStretch(1)
        cr.addWidget(self._btn(_("Stop"), self.produce_or_stop, kind="paper"))
        cr.addStretch(1)
        self.p_cancel.hide()
        pl.addWidget(self.p_cancel)
        pl.addStretch(84)
        self.page_stack.addWidget(patience)
        self.patience = patience
        rv.addWidget(self.page_stack, 1)
        self.rv = rv
        split.addWidget(right)
        split.setStretchFactor(0, 0)
        split.setStretchFactor(1, 1)
        split.setSizes([400, 800])
        self.split = split
        self.views.addWidget(shop)
        self.shop = shop
        self.last_out = ""

    def apply_style(self):
        pt = self.page_pt + (2 if self.reading else 0)
        self.setStyleSheet(f"""
            QMainWindow, QWidget {{ background: {C_BG}; color: {C_TEXT}; font-family: "{SANS_FAMILY}"; font-size: 10.5pt; }}
            QLabel, QCheckBox, QStackedWidget, QScrollArea {{ background: transparent; }}
            QToolTip {{ background: {C_PANEL}; color: {C_TEXT}; border: 1px solid {C_BORDER}; padding: 4px 6px; }}
            QLabel#muted, QLabel#hint, QLabel#patienceDetail {{ color: {C_MUTED}; }}
            QLabel#label {{ color: {C_MUTED}; font-weight: 600; font-size: 9pt; }}
            QLabel#danger {{ color: {C_DANGER_T}; }}
            QLabel#mono, QLabel#path {{ font-family: "{self.mono}"; font-size: 9pt; }}
            QLabel#path {{ color: {C_MUTED}; }}
            QLabel#h1 {{ font-size: 20pt; font-weight: 700; }}
            QLabel#lead {{ color: {C_MUTED}; font-size: 11.5pt; }}
            QLabel#name {{ font-weight: 700; }}
            QLabel#big {{ font-size: 15pt; font-weight: 700; }}
            QLabel#hint {{ padding: 14px 16px; font-size: 10pt; }}
            QLabel#patience {{ background: {PAPER}; color: {INK}; font-family: "{self.serif}"; font-size: 13pt; }}
            QLabel#patienceDetail {{ background: {PAPER}; color: {INK2}; font-family: "{self.mono}"; font-size: 9pt; }}
            QWidget#bar, QWidget#side {{ background: {C_PANEL2}; }}
            QWidget#bar {{ border-bottom: 1px solid {C_BORDER}; }}
            QWidget#side {{ border-right: 1px solid {C_BORDER}; }}
            QWidget#screen {{ background: #000000; }}
            QWidget#controls {{ background: {C_PANEL2}; }}
            QWidget#bilan {{ background: {C_PANEL2}; border-bottom: 1px solid {C_BORDER}; }}
            QWidget#production {{ background: {C_PANEL2}; border-top: 1px solid {C_BORDER}; }}
            QFrame#setuprow {{ background: {C_PANEL}; border: 1px solid {C_BORDER}; border-radius: 10px; }}
            QWidget#settings, QWidget#following, QWidget#finished, QWidget#between {{ background: {C_PANEL2}; }}
            QWidget#paper, QWidget#paper QWidget {{ background: {PAPER}; }}
            QWidget#paper QWidget#adsbar, QWidget#paper QWidget#adsbar QWidget {{ background: {AD_BAR}; }}
            QWidget#paper QWidget#adsbar {{ border-bottom: 1px solid #c9d2e8; }}
            QWidget#adsbar QLabel {{ color: {INK}; background: transparent; }}
            QWidget#adsbar QLabel#adsTitle {{ font-weight: 700; color: {AD_LINE}; }}
            QWidget#adsbar QLabel#adsMuted {{ color: {INK2}; font-size: 9.5pt; }}
            QWidget#adsbar QLabel#adsSource {{ color: {AD_LINE}; font-size: 9.5pt; font-weight: 600; }}
            QWidget#paper QWidget#adsbar QPushButton {{ background: #ffffff; color: {INK}; border-color: #c9d2e8; padding: 5px 12px; }}
            QWidget#paper QWidget#adsbar QPushButton[kind="adcut"] {{ background: {RAYE}; color: #4a1712; border-color: #e7aaa2; }}
            QWidget#paper QWidget#adsbar QPushButton[kind="adtime"] {{ background: transparent; border: none; color: {AD_LINE}; font-family: "{self.mono}"; font-size: 9pt; padding: 2px 4px; text-decoration: underline; }}
            QTextEdit {{ background: {PAPER}; color: {INK}; border: none; font-family: "{self.serif}"; font-size: {pt}pt; padding: 26px 20px; selection-background-color: {STABILO}; }}
            QListWidget#passages {{ background: {C_PANEL2}; border: none; outline: none; padding: 4px; }}
            QScrollBar:vertical {{ background: transparent; width: 10px; margin: 0; }} QScrollBar::handle:vertical {{ background: {C_BORDER}; min-height: 24px; border-radius: 5px; }}
            QTextEdit QScrollBar::handle:vertical {{ background: {RULE}; }}
            QScrollBar::add-line, QScrollBar::sub-line {{ height: 0; }} QScrollBar::add-page, QScrollBar::sub-page {{ background: transparent; }}
            QLineEdit, QComboBox {{ background: {C_PANEL}; color: {C_TEXT}; border: 1px solid {C_BORDER}; border-radius: 9px; padding: 7px 11px; }}
            QLineEdit:focus, QComboBox:focus {{ border-color: {C_ACCENT}; }}
            QComboBox::drop-down {{ border: none; width: 22px; }} QComboBox::down-arrow {{ image: none; border-left: 4px solid transparent; border-right: 4px solid transparent; border-top: 5px solid {C_MUTED}; margin-right: 8px; }}
            QComboBox QAbstractItemView {{ background: {C_PANEL}; color: {C_TEXT}; border: 1px solid {C_BORDER}; selection-background-color: {C_BORDER}; selection-color: {C_TEXT}; outline: none; }}
            QPushButton, QToolButton {{ background: {C_PANEL}; color: {C_TEXT}; border: 1px solid {C_BORDER}; border-radius: 9px; padding: 7px 14px; font-weight: 600; }}
            QToolButton::menu-indicator {{ image: none; width: 0; }}
            QPushButton:hover, QToolButton:hover {{ border-color: #454b5a; }}
            QPushButton:disabled {{ color: {C_MUTED}; border-color: {C_BORDER}; background: {C_PANEL}; }}
            QPushButton[kind="strong"] {{ background: {C_ACCENT}; border-color: {C_ACCENT}; color: #1b1205; padding: 10px 16px; }}
            QPushButton[kind="strong"]:hover {{ background: {C_ACCENT_H}; }}
            QPushButton[kind="strong"]:disabled {{ background: {C_PANEL}; border-color: {C_BORDER}; color: {C_MUTED}; }}
            QPushButton[kind="danger"] {{ background: transparent; border-color: {C_DANGER}; color: {C_DANGER_T}; }}
            QPushButton[kind="glyph"] {{ min-width: 30px; padding: 6px 8px; }}
            QPushButton[kind="paper"] {{ background: #ffffff; color: {INK}; border-color: #d5cebd; }}
            QWidget#seg {{ border: 1px solid {C_BORDER}; border-radius: 9px; background: {C_PANEL}; }}
            QPushButton#segbtn {{ border: none; border-radius: 0; background: {C_PANEL}; color: {C_MUTED}; padding: 7px 14px; }}
            QPushButton#segbtn[side="first"] {{ border-top-left-radius: 9px; border-bottom-left-radius: 9px; }}
            QPushButton#segbtn[side="last"] {{ border-top-right-radius: 9px; border-bottom-right-radius: 9px; }}
            QPushButton#segbtn:checked {{ background: {STABILO}; color: #1b1a12; }}
            QPushButton#segbtn[kind="erase"]:checked {{ background: #d9d4c7; color: #1b1a12; }}
            QPushButton#segbtn[kind="cut"]:checked {{ background: {RAYE}; color: #4a1712; }}
            QFrame#recent {{ background: {C_PANEL}; border: 1px solid {C_BORDER}; border-radius: 10px; }}
            QFrame#recent:hover {{ border-color: {C_ACCENT}; }}
            QFrame#recent[absent="true"] {{ color: {C_MUTED}; }}
            QFrame#recent QLabel {{ background: transparent; }}
            QLabel#recentName {{ font-weight: 600; }}
            QCheckBox {{ spacing: 8px; }} QCheckBox::indicator {{ width: 15px; height: 15px; border: 1px solid {C_MUTED}; border-radius: 4px; background: {C_PANEL}; }}
            QCheckBox::indicator:checked {{ background: {C_ACCENT}; border-color: {C_ACCENT}; }}
            QSlider::groove:horizontal {{ height: 4px; background: {C_BORDER}; border-radius: 2px; }} QSlider::handle:horizontal {{ width: 12px; margin: -5px 0; background: {C_TEXT}; border-radius: 6px; }}
            QSlider::sub-page:horizontal {{ background: {C_ACCENT}; border-radius: 2px; }}
            QProgressBar {{ border: none; background: #262a34; border-radius: 3px; }} QProgressBar::chunk {{ background: {C_ACCENT}; border-radius: 3px; }}
            QWidget#paper QProgressBar {{ background: {RULE}; }}
            QWidget#paper QPushButton, QWidget#paper QComboBox {{ background: #ffffff; color: {INK}; border-color: #d5cebd; }}
            QWidget#paper QComboBox QAbstractItemView {{ background: #ffffff; color: {INK}; selection-background-color: {RULE}; selection-color: {INK}; }}
            QSplitter::handle {{ background: {C_BORDER}; width: 1px; }}
            QWidget#paper QTableView {{ background: {PAPER}; color: {INK}; border: none; font-size: {max(8, pt - 1)}pt; selection-background-color: {RULE}; selection-color: {INK}; outline: none; }}
            QWidget#paper QTableView::item {{ padding: 4px 8px; border-bottom: 1px solid {RULE}; }}
            QWidget#paper QTableView::item:selected {{ background: {RULE}; color: {INK}; }}
            QWidget#paper QHeaderView {{ background: {PAPER}; }}
            QWidget#paper QHeaderView::section {{ background: {PAPER}; color: {INK2}; border: none; border-bottom: 1px solid {RULE}; padding: 4px 8px; font-weight: 600; font-size: 9pt; }}
            QWidget#paper QTableView QPlainTextEdit {{ background: #ffffff; color: {INK}; border: 1px solid {C_ACCENT}; font-size: {max(8, pt - 1)}pt; padding: 2px 6px; }}
            QWidget#paper QTableView QLineEdit {{ background: #ffffff; color: {INK}; border: 1px solid {C_ACCENT}; border-radius: 0; padding: 2px 6px; font-family: "{self.mono}"; }}
            QTableCornerButton::section {{ background: {PAPER}; border: none; }}
            QLabel#overlay {{ background: rgba(0, 0, 0, 0.55); color: #ffffff; font-family: Arial, "{SANS_FAMILY}"; font-weight: 600; padding: 2px 10px; border-radius: 4px; }}
            QWidget#controls, QWidget#paper QWidget#controls, QWidget#controls QWidget {{ background: {C_PANEL2}; }}
            QWidget#controls QPushButton, QWidget#controls QComboBox {{ background: {C_PANEL}; color: {C_TEXT}; border-color: {C_BORDER}; }}
            QWidget#controls QLabel {{ background: transparent; color: {C_TEXT}; }}
            QMenu {{ background: {C_PANEL}; color: {C_TEXT}; border: 1px solid {C_BORDER}; padding: 4px; }}
            QMenu::item {{ padding: 6px 18px; border-radius: 6px; }} QMenu::item:selected {{ background: {C_BORDER}; }}
            QMenu::separator {{ height: 1px; background: {C_BORDER}; margin: 4px 8px; }}
        """)
        if self.tokens:
            self.page.rebuild()
        self.fit_measure()
        if hasattr(self, "editor"):
            self.editor.refont()
            self.place_overlay()

    # ---- the two views ----
    def show_home(self):
        if self.thread and not (self.task and self.task.get("download")):
            return
        self.stop_preview()
        self.player.stop()
        self.player.setMedia(QMediaContent())
        self.project, self.tokens, self.cuts = None, [], []
        self.texts, self.view, self.project_file, self.cues = {}, "src", None, {}
        self.ads, self.ad_text_times = {}, []
        self.subs_mode = False
        self.b_subs.setChecked(False)
        self.page_stack.setCurrentWidget(self.page_box)
        self.refresh_overlay()
        self.page.set_tokens([], [])
        self.refresh_ads()
        self.views.setCurrentWidget(self.home)
        self.h_error.setText("")
        self.refresh_recents()
        self.h_field.setFocus()

    def refresh_recents(self):
        while self.h_recents.count():
            item = self.h_recents.takeAt(0)
            if item.widget():
                item.widget().deleteLater()
        rows = []
        try:
            for d in Path(PROJECTS_DIR).iterdir():
                pj = read_json(d / "project.json")
                if pj and pj.get("source"):
                    stamp = max((f.stat().st_mtime for f in d.iterdir() if f.is_file()), default=0)
                    rows.append((stamp, pj))
        except OSError:
            pass
        rows.sort(key=lambda r: -r[0])
        seen = set()
        for _stamp, pj in rows:
            if pj["source"] in seen:
                continue
            seen.add(pj["source"])
            w = Recent(pj["source"], pj.get("type", "video"), float(pj.get("duration", 0)), os.path.exists(pj["source"]))
            w.clicked.connect(lambda path: self.open_source(path, None))
            self.h_recents.addWidget(w)
            if len(seen) >= 8:
                break
        self.h_resume.setVisible(bool(seen))

    def name_home_open(self):
        """The button that opens says where the text will come from: the subtitles given, or a
        transcription in the language named."""
        if self.h_srt.text().strip():
            self.h_open.setText(_("Open · text from the subtitles"))
        else:
            self.h_open.setText(_("Open · language: %1", spoken_name(self.h_lang.currentData())))

    def home_srt(self):
        """The subtitle file given on the home page: its path, None without one, False (and the
        reason shown) when it holds no subtitle."""
        srt = self.h_srt.text().strip()
        if not srt:
            return None
        if not os.path.isfile(srt):
            self.h_error.setText(_("This file cannot be read."))
            return False
        if not read_srt(srt):
            self.h_error.setText(_("No subtitle in this file."))
            return False
        return srt

    def ask_home_srt(self):
        if self.thread:
            return
        text = self.h_field.text().strip()
        start = str(Path(text).parent) if os.path.isfile(text) else (self.cfg.get("last_dir") or os.path.expanduser("~"))
        path, _f = QtWidgets.QFileDialog.getOpenFileName(self, _("Open the subtitles of this file"), start, _("Subtitles (*.srt)"))
        if path:
            self.h_srt.setText(path)
            if not text and media_beside(path):
                self.h_field.setText(media_beside(path))

    def home_open(self):
        text = self.h_field.text().strip()
        self.h_error.setText("")
        if not text:
            self.h_error.setText(_("Give a file or an address."))
            return
        if os.path.isfile(text) and text.lower().endswith(".srt"):
            # the subtitles given where the video goes: the video of the same name beside them
            media = media_beside(text)
            if not media:
                self.h_srt.setText(text)
                self.h_field.clear()
                self.h_error.setText(_("This is a subtitle file: give the video or the recording it goes with as well."))
                return
            self.h_srt.setText(text)
            self.h_field.setText(media)
            text = media
        srt = self.home_srt()
        if srt is False:
            return
        if is_url(text):
            self.open_url(text, srt)
        elif os.path.isfile(text) and text.endswith(PROJECT_EXT):
            self.open_project_file(text)
        elif os.path.isfile(text):
            self.open_source(text, srt)
        else:
            self.h_error.setText(_("This file cannot be read."))

    def set_reading(self, on):
        """Reading: the page alone across the window, the picture hidden and the player's
        controls under the text. The highlighting stays."""
        self.reading = bool(on)
        if self.reading and self.subs_mode:
            self.set_subtitles(False)
        self.b_read.setChecked(self.reading)
        self.b_read.setText(_("Edit") if self.reading else _("Read"))
        if self.reading:
            self.side.hide()
            self.rv.addWidget(self.controls)
        else:
            self.rv.removeWidget(self.controls)
            self.sv.insertWidget(1, self.controls)
            self.side.show()
        self.fill_ads_bar()
        self.apply_style()

    def resizeEvent(self, e):
        super().resizeEvent(e)
        self.fit_measure()

    def fit_measure(self):
        """The text no wider than about 72 characters, centred on the page (as the original page)."""
        if not hasattr(self, "page"):
            return
        fm = QtGui.QFontMetrics(QtGui.QFont(self.serif, self.page_pt + (2 if self.reading else 0)))
        chars = fm.averageCharWidth() * 72 + GUTTER + 48
        margin = max(0, (self.page.width() - chars) // 2)
        self.page.setViewportMargins(margin, 8, margin, 8)

    def save_text(self):
        if not self.tokens or not self.project:
            return
        src = Path(self.project["source"])
        out, _f = QtWidgets.QFileDialog.getSaveFileName(self, _("Save the text"), str(src.with_suffix(".txt")), _("Text (*.txt)"))
        if not out:
            return
        try:
            with open(out, "w", encoding="utf-8") as f:
                f.write(self.page.plain_text())
        except OSError as ex:
            self.say(str(ex))
            return
        self.say(_("Text saved: %1", out))

    def copy_text(self):
        if not self.tokens:
            return
        QtWidgets.QApplication.clipboard().setText(self.page.plain_text())
        self.say(_("Text copied."))

    def resize_text(self, d):
        self.page_pt = max(9, min(28, self.page_pt + d))
        self.cfg["page_pt"] = self.page_pt
        save_config(self.cfg)
        self.apply_style()

    def enable(self, loaded):
        for w in (self.format, self.b_preview, self.b_clear, self.b_silences, self.b_read, self.b_subs, self.b_text, self.b_undo, self.b_redo,
                  self.b_project, self.subs, self.srt_files, self.lang_box):
            w.setEnabled(loaded)
        self.sound.setEnabled(loaded and bool(self.project and self.project.get("audio")))
        self.caption_style.setEnabled(loaded and (self.subs.currentData() or "none") != "none")
        self.refresh_frame_option()
        for w in (self.b_highlight, self.b_erase, self.b_strike, self.b_keep, self.b_cut):
            w.setEnabled(loaded and not self.subs_mode)
        self.b_produce.setEnabled(loaded and bool(self.cuts) and self.thread is None)

    # ---- opening ----
    def dragEnterEvent(self, e):
        if e.mimeData().hasUrls():
            e.acceptProposedAction()

    def dropEvent(self, e):
        self.open_dropped(e.mimeData().urls())

    def open_dropped(self, urls):
        """Files or a link dropped on the window, or handed by the Finder (open with, the Dock)."""
        paths = [u.toLocalFile() for u in urls if u.isLocalFile()]
        srt = next((p for p in paths if p.lower().endswith(".srt")), None)
        media = next((p for p in paths if Path(p).suffix.lower() in EXT_VIDEO | EXT_AUDIO), None)
        link = next((u.toString() for u in urls if not u.isLocalFile() and is_url(u.toString())), None)
        project = next((p for p in paths if p.endswith(PROJECT_EXT)), None)
        if project:
            self.open_project_file(project)
        elif media:
            if not srt and self.views.currentWidget() is self.home:
                srt = self.home_srt()       # the subtitles already given on the home page
                if srt is False:
                    return
            self.open_source(media, srt)
        elif srt and self.project:
            self.load_srt(srt)
        elif srt:
            # subtitles alone, nothing open: kept on the home page, with the video of the same name beside them
            self.show_home()
            self.h_srt.setText(srt)
            if not self.h_field.text().strip() and media_beside(srt):
                self.h_field.setText(media_beside(srt))
        elif link:
            self.open_url(link)

    def ask_url(self):
        if self.thread:
            return
        self.show_home()
        clip = QtWidgets.QApplication.clipboard().text().strip()
        if is_url(clip):
            self.h_field.setText(clip)
        self.h_field.setFocus()
        self.h_field.selectAll()

    def open_url(self, url, given=None):
        """`given`: subtitles of the person's own, used in place of the ones the site has."""
        if self.thread or not is_url(url):
            return
        if not ffmpeg_exe():
            self.say(_("ffmpeg was not found. Install it (ffmpeg.org) and start again."))
            return
        self.views.setCurrentWidget(self.home)
        self.h_field.setText(url)
        self.h_error.setText("")
        folder = downloads_dir()
        language = self.h_lang.currentData() or ""
        self.task = {"cancelled": False, "proc": None, "download": True}
        task = self.task

        def work(w):
            exe = ytdlp_exe()
            if not exe:
                try:
                    exe = fetch_ytdlp(lambda f: w.progress.emit(0.1 * f, _("Fetching yt-dlp (once)…")), lambda: w.cancelled or task["cancelled"])
                except Cancelled:
                    raise
                except Exception as ex:      # noqa: BLE001
                    exe = shutil.which("yt-dlp")      # the system's, as it is, rather than nothing
                    if not exe:
                        raise RuntimeError(_("yt-dlp could not be fetched (no network?): %1", str(ex)[:200]))
            checked = update_ytdlp(exe, lambda: w.progress.emit(0.1, _("Updating yt-dlp…")))
            fetch = lambda: download_media(task, exe, url, folder, language, lambda f, t: w.progress.emit(0.1 + 0.9 * f, t))
            try:
                return fetch()
            except Cancelled:
                raise
            except Exception:      # noqa: BLE001
                # Turned away: a yt-dlp newer than this morning's may have come out since. One more
                # try if there is one; the first refusal is the one shown otherwise.
                if checked or not update_ytdlp(exe, lambda: w.progress.emit(0.1, _("Updating yt-dlp…")), force=True):
                    raise
                return fetch()

        def done(result):
            self.task = None
            self.h_follow.hide()
            self.h_open.setEnabled(True)
            media, srt = result
            self.open_source(media, given or srt, own=bool(given))
            vid = youtube_id(url)
            if vid and self.project and self.project["source"] == os.path.abspath(media) and self.ads.get("video") != vid:
                self.ads = {"video": vid, "dismissed": self.ads.get("dismissed") or []}
                self.save_ads()
                self.start_sponsorblock()

        def failed(msg):
            self.task = None
            self.h_follow.hide()
            self.h_open.setEnabled(True)
            self.h_error.setText(msg or _("Cancelled."))
        self.h_open.setEnabled(False)
        self.h_follow.show()
        self.h_gauge.setValue(0)
        self.h_msg.setText(_("Downloading…"))
        self.run_in_background(work, done, failed)

    def ask_open(self):
        if self.thread:
            return
        start = self.cfg.get("last_dir") or os.path.expanduser("~")
        exts = " ".join("*" + e for e in sorted(EXT_VIDEO | EXT_AUDIO))
        path, _f = QtWidgets.QFileDialog.getOpenFileName(self, _("Open a video or a recording"), start,
                                                         _("Video and audio files") + f" ({exts});;" + _("Project (*.rve.json)"))
        if path and path.endswith(PROJECT_EXT):
            self.open_project_file(path)
        elif path:
            self.open_source(path, None)

    def ask_srt(self):
        if not self.project or self.thread:
            return
        start = str(Path(self.project["source"]).parent)
        path, _f = QtWidgets.QFileDialog.getOpenFileName(self, _("Open the subtitles of this file"), start, _("Subtitles (*.srt)"))
        if path:
            self.load_srt(path)

    def ask_transcribe(self):
        """The language and the model, then the text is made again (the highlighting stays, by time)."""
        if not self.project or self.thread:
            return
        dlg = QtWidgets.QDialog(self)
        dlg.setWindowTitle(_("Transcribe again…"))
        v = QtWidgets.QVBoxLayout(dlg)
        v.setContentsMargins(18, 16, 18, 14)
        v.setSpacing(10)
        row = QtWidgets.QHBoxLayout()
        lang = QtWidgets.QComboBox()
        for code, name in LANGUAGES:
            lang.addItem(_("recognised automatically") if not code else name, code)
        lang.setCurrentIndex(0)           # found by listening, whatever was chosen for the last text
        model = QtWidgets.QComboBox()
        model.addItems(MODELS)
        model.setCurrentText(self.h_model.currentText())
        lab = QtWidgets.QLabel(_("Spoken language"))
        lab.setObjectName("muted")
        row.addWidget(lab)
        row.addWidget(lang)
        lab = QtWidgets.QLabel(_("model"))
        lab.setObjectName("muted")
        row.addWidget(lab)
        row.addWidget(model)
        v.addLayout(row)
        buttons = QtWidgets.QHBoxLayout()
        buttons.addStretch(1)
        buttons.addWidget(self._btn(_("Cancel"), dlg.reject))
        go = self._btn(_("Transcribe · language: %1", spoken_name("")), dlg.accept, kind="strong")
        lang.currentIndexChanged.connect(lambda _i: go.setText(_("Transcribe · language: %1", spoken_name(lang.currentData()))))
        buttons.addWidget(go)
        v.addLayout(buttons)
        if dlg.exec_() == QtWidgets.QDialog.Accepted:
            self.h_lang.setCurrentIndex(lang.currentIndex())
            self.h_model.setCurrentText(model.currentText())
            self.start_transcription()

    def retry_transcription(self):
        self.h_lang.setCurrentIndex(self.p_lang.currentIndex())
        self.h_model.setCurrentText(self.p_model.currentText())
        self.start_transcription()

    def open_source(self, path, srt, project=None, own=True):
        """Opens a video or a recording; with `project` (the content of a project file) its text,
        translations and highlighting take the place of what the project folder holds. With `srt`
        the text comes from these subtitles, without transcription; `own` False for the ones a
        site gave with a download (their cutting is not kept)."""
        if self.thread:
            return
        if not ffmpeg_exe():
            self.say(_("ffmpeg was not found. Install it (ffmpeg.org) and start again."))
            return
        self.stop_preview()
        self.player.stop()
        info = probe(path)
        if not info:
            self.say(_("This file cannot be read."))
            return
        self.cfg["last_dir"] = str(Path(path).parent)
        save_config(self.cfg)
        d = project_dir(path)
        self.project = dict(info, source=os.path.abspath(path), dir=str(d))
        write_json(d / "project.json", {k: v for k, v in self.project.items() if k != "dir"})
        self.project_file = None
        if project:
            self.install_project(d, project)
        self.ads = read_json(d / "ads.json", {}) or {}
        self.ad_text_times, self.ad_items, self.ads_open = [], [], False
        if self.ads.get("video") and not self.ads.get("checked"):
            self.start_sponsorblock()
        self.a_name.setText(Path(path).name)
        self.detail = (_("Video") if info["type"] == "video" else _("Recording")) + " · " + plain(info["duration"])
        self.show_project_name()
        self.tokens, self.cuts, self.texts, self.view, self.cues = [], [], {}, "src", {}
        self.selection_origin = None
        self.subs_mode = False
        self.b_subs.setChecked(False)
        self.page_stack.setCurrentWidget(self.page_box)
        self.refresh_overlay()
        self.page.set_tokens([], [])
        self.lang_box.hide()
        self.format.clear()
        if info["type"] == "video":
            self.format.addItem(_("A video (MP4)"), "mp4")
        self.screen.setVisible(info["type"] == "video")
        if info.get("audio") is not None:
            for fmt in ("mp3", "m4a", "wav"):
                self.format.addItem(_("The sound alone (%1)", fmt.upper()), fmt)
        else:
            self.sound.blockSignals(True)
            self.sound.setCurrentIndex(0)
            self.sound.blockSignals(False)
        if project and (project.get("output") or {}).get("format"):
            k = self.format.findData(project["output"]["format"])
            if k >= 0:
                self.format.setCurrentIndex(k)
        self.b_preview.setText(_("▶ Watch the edit") if info["type"] == "video" else _("▶ Listen to the edit"))
        self.b_watch.setText(_("Watch") if info["type"] == "video" else _("Listen"))
        self.media_ok = True
        self.player.setMedia(QMediaContent(QtCore.QUrl.fromLocalFile(os.path.abspath(path))))
        if Path(path).suffix.lower() == ".mp3":
            src = os.path.abspath(path)
            threading.Thread(target=lambda: self.listening_ready.emit(src, listening_copy(src, d)), daemon=True).start()
        self.slider.setMaximum(int(info["duration"] * 1000))
        self.views.setCurrentWidget(self.shop)
        self.show_production("settings")
        self.status.hide()
        self.enable(False)
        self.set_reading(False)
        # a text already made for this file, or subtitles beside it
        saved = read_json(d / "transcription.json")
        beside = Path(path).with_suffix(".srt")
        self.h_srt.clear()
        if srt:
            self.load_srt(srt, own=own)
        elif saved and saved.get("tokens"):
            self.show_tokens(saved["tokens"], saved.get("origin", "transcription"), bool(saved.get("estimated")), saved.get("language", ""))
        elif beside.exists():
            self.load_srt(str(beside))
        else:
            self.start_transcription()

    def use_listening_copy(self, source, copy):
        """The AAC copy of an MP3 takes its place in the player, at the same moment and speed."""
        if not self.project or self.project.get("source") != source or copy == source:
            return
        pos = self.player.position()
        rate = self.player.playbackRate()
        playing = self.player.state() == QMediaPlayer.PlayingState

        def restore(status):
            if status in (QMediaPlayer.LoadedMedia, QMediaPlayer.BufferedMedia):
                try:
                    self.player.mediaStatusChanged.disconnect(restore)
                except TypeError:
                    pass
                if rate and rate != 1.0:
                    self.player.setPlaybackRate(rate)
                if pos:
                    self.player.setPosition(pos)
                if playing:
                    self.player.play()
        self.player.mediaStatusChanged.connect(restore)
        self.player.setMedia(QMediaContent(QtCore.QUrl.fromLocalFile(copy)))
        if self.player.mediaStatus() in (QMediaPlayer.LoadedMedia, QMediaPlayer.BufferedMedia):
            restore(self.player.mediaStatus())

    def say(self, text):
        if self.views.currentWidget() is self.home:
            self.h_error.setText(text)
        else:
            self.status.setText(text)
            self.status.setVisible(bool(text))

    # ---- the waiting view ----
    def memory_ok(self, need_mb, hint=""):
        """Before a heavy step: True to go on. Asks when the free memory is under the step's need
        (plus a margin) or when macOS says it is under pressure; the person closes apps and
        checks again, goes on anyway, or cancels."""
        while True:
            free, pressure = available_mb(), memory_pressure()
            short = 0 < free < need_mb + MEMORY_MARGIN_MB
            if not short and pressure < 2:
                return True
            if short:
                text = _("About %1 GB of memory are free on this computer, and this step needs about %2 GB. Close the apps that use the most memory (a browser with many tabs, another editor, a local model…), then « Check again ». Going on anyway may slow the computer down, or freeze it.",
                         *(f"{v / 1024:.1f}".replace(".", "." if _LANG == "en" else ",") for v in (free, need_mb)))
            else:
                text = _("The computer says its memory is under pressure. Close the apps that use the most memory (a browser with many tabs, another editor, a local model…), then « Check again ». Going on anyway may slow the computer down, or freeze it.")
            box = QtWidgets.QMessageBox(self)
            box.setIcon(QtWidgets.QMessageBox.Warning)
            box.setWindowTitle(_("Not enough free memory"))
            box.setText(text + ("\n\n" + hint if hint else ""))
            again = box.addButton(_("Check again"), QtWidgets.QMessageBox.AcceptRole)
            go = box.addButton(_("Go on anyway"), QtWidgets.QMessageBox.DestructiveRole)
            box.addButton(_("Cancel"), QtWidgets.QMessageBox.RejectRole)
            box.setDefaultButton(again)
            box.exec_()
            if box.clickedButton() is go:
                return True
            if box.clickedButton() is not again:
                return False

    def wait(self, message, detail="", failed=False):
        self.page_stack.setCurrentWidget(self.patience)
        self.p_msg.setText(message)
        self.p_detail.setText(detail)
        self.p_gauge.setVisible(not failed)
        self.p_retry.setVisible(failed)
        if failed:
            self.p_lang.setCurrentIndex(self.h_lang.currentIndex())
            self.p_model.setCurrentText(self.h_model.currentText())

    # ---- text: subtitles or transcription ----
    def run_in_background(self, fn, on_done, on_failed):
        self.thread = QtCore.QThread(self)
        self.worker = Worker(fn)
        self.worker.moveToThread(self.thread)
        self.thread.started.connect(self.worker.run)

        def finish():
            self.thread.quit()
            self.thread.wait(2000)
            self.thread, self.worker = None, None

        def done(result):
            finish()
            on_done(result)

        def failed(msg):
            finish()
            on_failed(msg)
        self.worker.done.connect(done)
        self.worker.failed.connect(failed)
        self.worker.progress.connect(self.on_progress)
        self.thread.start()

    def on_progress(self, fraction, text):
        if getattr(self, "setup_run", None) and self.views.currentWidget() is self.setup:
            self.setup_say(text)   # the getting started: under its bar and in its details
            return
        if self.task and self.task.get("download"):
            self.h_gauge.setValue(int(fraction * 1000))
            self.h_msg.setText(text)
        elif self.task is not None and not self.task.get("page"):
            self.progress.setValue(int(fraction * 1000))
            self.f_text.setText(text)
        else:
            self.p_gauge.setValue(int(fraction * 1000))
            self.p_detail.setText(text)

    def selection_to_times(self, d):
        """Before another text takes the place of the project's: what was highlighted is kept in
        seconds, from the text on the page or, when the file is only being opened, the saved one."""
        sel = read_json(d / "selection.json", {}) or {}
        if self.tokens:
            self.selection_by_times(sel)
        elif "ranges" in sel:
            view = sel.get("view", "src")
            saved = read_json(d / ("transcription.json" if view == "src" else f"translation-{view}.json"), {}) or {}
            old = saved.get("tokens") or []
            n = len(old)
            sel["times"] = [[old[i][1], old[j][2]] for i, j in clean_ranges(sel.get("ranges") or [], n)]
            sel["struck_times"] = [[old[i][1], old[j][2]] for i, j in clean_ranges(sel.get("struck") or [], n)]
            sel.pop("ranges", None)
            sel.pop("struck", None)
        else:
            return
        write_json(d / "selection.json", sel)

    def load_srt(self, path, own=True):
        """The text of the project read from a subtitle file, its words placed on the sound; no
        transcription. `own`: the person's file, whose cues stay the subtitles of the project as
        they are (the subtitle editor shows them, « Save the subtitles… » writes them back)."""
        if self.thread or not self.project:
            return
        cues = read_srt(path)
        if not cues:
            self.say(_("No subtitle in this file."))
            if not self.tokens:
                self.wait(_("The transcription failed."), _("No subtitle in this file."), failed=True)
            return
        # the language: named by the file ('talk.fr.srt'), chosen by hand, or the one of the text these subtitles replace
        d = Path(self.project["dir"])
        language = srt_language(path) or self.h_lang.currentData() or (read_json(d / "transcription.json", {}) or {}).get("language", "")
        wav = d / "audio16k.wav"
        duration = self.project["duration"]
        src = self.project["source"]

        has_audio = bool(self.project.get("audio"))

        def work(w):
            w.progress.emit(0.1, _("Extracting the sound…"))
            extract_audio(src, wav, duration=duration, has_audio=has_audio)
            w.progress.emit(0.6, _("Looking for the words in the sound…"))
            return tokens_from_srt(cues, wav, duration)

        def done(tokens):
            self.selection_to_times(d)
            self.forget_cues("src")
            write_json(d / "transcription.json", {"tokens": tokens, "origin": "subtitles", "estimated": True, "language": language})
            if own:
                write_json(d / "cues-src.json", {"language": language, "edited": False, "file": True,
                                                 "cues": [[round(a, 3), round(b, 3), two_lines(text)] for a, b, text in cues]})
            self.show_tokens(tokens, "subtitles", True, language)

        def failed(msg):
            self.wait(_("The transcription failed."), msg or _("Cancelled."), failed=True)
        self.wait(_("Reading the file…"))
        self.run_in_background(work, done, failed)

    def ask_language(self, chosen, heard_code):
        """The language chosen by hand is plainly not the one heard: asked before transcribing,
        the language heard first. → the language to transcribe in, or None (cancelled)."""
        dlg = QtWidgets.QDialog(self)
        dlg.setWindowTitle(_("Which language is spoken?"))
        v = QtWidgets.QVBoxLayout(dlg)
        v.setContentsMargins(18, 16, 18, 14)
        v.setSpacing(10)
        text = QtWidgets.QLabel(_("Language heard: %1. Language chosen: %2.", spoken_name(heard_code), spoken_name(chosen)))
        text.setWordWrap(True)
        v.addWidget(text)
        answer = []
        for code, kind in ((heard_code, "strong"), (chosen, None)):
            v.addWidget(self._btn(_("Transcribe · language: %1", spoken_name(code)),
                                  lambda _c=False, code=code: (answer.append(code), dlg.accept()), kind=kind))
        row = QtWidgets.QHBoxLayout()
        row.addStretch(1)
        row.addWidget(self._btn(_("Cancel"), dlg.reject))
        v.addLayout(row)
        dlg.exec_()
        return answer[0] if answer else None

    def start_transcription(self, language=None, heard=None, check=True):
        """`language` None = the one of the home page; `heard` a detection already made for this
        file, `check` False once the person has answered the question about the language."""
        if self.thread or not self.project:
            return
        d = Path(self.project["dir"])
        wav = d / "audio16k.wav"
        duration = self.project["duration"]
        src = self.project["source"]
        language = (self.h_lang.currentData() or "") if language is None else language
        # a language kept by the person after the question is not asked about again for this file
        kept = (read_json(d / "language.json", {}) or {}).get("kept", [])
        check = check and language not in kept
        model_size = self.h_model.currentText()
        if free_gpu({}, wait=False):
            time.sleep(1.0)                     # the model Ollama just dropped leaves the memory
        if not self.memory_ok(transcription_need_mb(model_size, duration),
                              _("A smaller transcription model needs less memory.") if model_size in ("medium", "large-v3") else ""):
            if not self.tokens:
                self.wait(_("The transcription failed."), _("Cancelled."), failed=True)
            return
        self.cfg["model"] = model_size
        save_config(self.cfg)
        # what was highlighted stays, by time, when the text is made again
        if self.tokens:
            sel = read_json(d / "selection.json", {}) or {}
            self.selection_by_times(sel)
            write_json(d / "selection.json", sel)

        has_audio = bool(self.project.get("audio"))

        def work(w):
            if not whisper_available():
                install_whisper(lambda t: w.progress.emit(0.01, t), lambda: w.cancelled)
            w.progress.emit(0.02, _("Extracting the sound…"))
            extract_audio(src, wav, duration=duration, has_audio=has_audio)
            free_gpu({}, wait=False)
            w.progress.emit(0.05, _("Loading the model %1 (downloaded once)…", model_size))
            try:
                words, lang, found = transcribe(wav, language, model_size, duration,
                                                lambda f: w.progress.emit(0.05 + 0.93 * f, _("Transcribing… %1 %", int(f * 100))),
                                                lambda: w.cancelled,
                                                listening=lambda: w.progress.emit(0.05, _("Listening for the spoken language…")),
                                                check=check, heard=heard)
            except LanguageDoubt as doubt:
                return "doubt", doubt.heard, doubt.suggested
            if not words:
                raise RuntimeError(_("No speech was found in this file."))
            return tokens_from_words(words, duration), lang, found

        def done(result):
            if result[0] == "doubt":
                _d, found, suggested = result
                answer = self.ask_language(language, suggested)
                if answer is None:
                    if not self.tokens:
                        self.wait(_("The transcription failed."), _("Cancelled."), failed=True)
                    else:
                        self.show_view(self.view if self.view in self.texts else "src", first=True)
                    return
                if answer == language:
                    info = read_json(d / "language.json", {}) or {}
                    info["kept"] = sorted(set(info.get("kept", [])) | {language})
                    write_json(d / "language.json", info)
                self.h_lang.setCurrentIndex(max(0, self.h_lang.findData(answer)))     # what a retry offers
                self.start_transcription(answer, heard=found, check=False)
                return
            tokens, lang, found = result
            heard_code = (found or {}).get("language", "")
            self.forget_cues("src")
            write_json(d / "transcription.json", {"tokens": tokens, "origin": "transcription", "estimated": False,
                                                  "language": lang, "heard": heard_code})
            self.show_tokens(tokens, "transcription", False, lang)

        def failed(msg):
            self.wait(_("The transcription failed."), msg or _("Cancelled."), failed=True)
        self.wait(_("Transcribing…"))
        self.run_in_background(work, done, failed)

    def show_tokens(self, tokens, origin, estimated, language=""):
        """The original text is ready: it and the translations of the project folder become the
        views, and the page shows the one the project was on."""
        d = Path(self.project["dir"])
        self.src_lang = language or ""
        self.ad_text_times = [(tokens[a][1], tokens[b][2]) for a, b in ad_passages(tokens)]
        self.texts = {"src": {"tokens": tokens, "origin": origin, "estimated": estimated, "language": self.src_lang}}
        for f in sorted(d.glob("translation-*.json")):
            tr = read_json(f)
            if tr and tr.get("tokens") and tr.get("language"):
                self.texts[tr["language"]] = {"tokens": tr["tokens"], "origin": "translation", "estimated": True, "language": tr["language"]}
        self.cues = {}
        for f in sorted(d.glob("cues-*.json")):
            c = read_json(f)
            key = f.stem[5:]
            if c and isinstance(c.get("cues"), list) and (key == "src" or key in self.texts):
                self.cues[key] = {"language": c.get("language", ""), "cues": [list(x) for x in c["cues"]], "edited": bool(c.get("edited")),
                                  "file": bool(c.get("file"))}
        sel = read_json(d / "selection.json", {}) or {}
        view = sel.get("view", "src")
        self.selection_origin = None
        self.show_project_name()
        # the next file is listened to for its language again, whatever was chosen for this one
        self.h_lang.setCurrentIndex(0)
        self.show_view(view if view in self.texts else "src", first=True)

    def selection_by_times(self, sel):
        """The highlighting kept in seconds, for a text whose words are about to change."""
        n = len(self.tokens)
        sel["times"] = [[self.tokens[i][1], self.tokens[j][2]] for i, j in clean_ranges(self.page.ranges(), n)]
        sel["struck_times"] = [[self.tokens[i][1], self.tokens[j][2]] for i, j in clean_ranges(self.page.struck_ranges(), n)]
        sel.pop("ranges", None)
        sel.pop("struck", None)

    def show_view(self, key, first=False):
        """The page shows the original text or a translation. The highlighting is kept in
        seconds and finds its words in the other text (the rule of monter.py), while returning to
        the view where the marks were made restores them word for word without round-trip drift."""
        if key not in self.texts or self.thread:
            return
        if hasattr(self, "editor"):
            self.editor.commit_active()
        d = Path(self.project["dir"])
        sel = read_json(d / "selection.json", {}) or {}
        text = self.texts[key]
        tokens = text["tokens"]
        if not first and self.tokens:
            if self.selection_origin and self.selection_origin[0] == key:
                sel["ranges"] = [list(r) for r in self.selection_origin[1]]
                sel["struck"] = [list(r) for r in self.selection_origin[2]]
                sel.pop("times", None)
                sel.pop("struck_times", None)
            elif self.selection_origin and self.selection_origin[0] in self.texts:
                orig_toks = self.texts[self.selection_origin[0]]["tokens"]
                on = len(orig_toks)
                t_ranges = [[orig_toks[i][1], orig_toks[j][2]] for i, j in clean_ranges(self.selection_origin[1], on)]
                t_struck = [[orig_toks[i][1], orig_toks[j][2]] for i, j in clean_ranges(self.selection_origin[2], on)]
                sel["ranges"] = ranges_from_times(tokens, t_ranges)
                sel["struck"] = ranges_from_times(tokens, t_struck)
                sel.pop("times", None)
                sel.pop("struck_times", None)
            else:
                self.selection_by_times(sel)
        if "times" in sel and "ranges" not in sel:
            sel["ranges"] = ranges_from_times(tokens, sel.pop("times") or [])
            sel["struck"] = ranges_from_times(tokens, sel.pop("struck_times", None) or [])
        else:
            sel.pop("times", None)
            sel.pop("struck_times", None)
        if first:
            self.selection_origin = (key, [list(r) for r in (sel.get("ranges") or [])], [list(r) for r in (sel.get("struck") or [])])
        sel["view"] = key
        write_json(d / "selection.json", sel)
        self.view = key
        self.tokens, self.origin, self.estimated = tokens, text["origin"], text["estimated"]
        self._loading_view = True
        try:
            self.set_mode(sel.get("mode", "keep"), quiet=True)
            self.page.set_tokens(tokens, sel.get("ranges", []), text["origin"], sel.get("struck") or [])
            self.rebuild_language_switch()
            self.rebuild_subtitle_options()
            self.enable(True)
            self.on_selection()
        finally:
            self._loading_view = False
        if self.subs_mode:
            self.show_editor()
        else:
            self.page_stack.setCurrentWidget(self.page_box)
            self.refresh_overlay()

    def view_code(self):
        """The language of the text on the page ('' when the original's is unknown)."""
        return self.src_lang if self.view == "src" else self.view

    def rebuild_language_switch(self):
        lay = self.lang_box.layout()
        while lay.count():
            item = lay.takeAt(0)
            if item.widget():
                item.widget().hide()
                item.widget().deleteLater()
        keys = ["src"] + sorted(k for k in self.texts if k != "src")
        self.lang_box.setVisible(len(keys) > 1)
        if len(keys) < 2:
            return
        buttons = []
        for k in keys:
            b = self._btn(lang_label(self.src_lang if k == "src" else k), lambda _c=False, k=k: self.show_view(k),
                          tip=_("Original") if k == "src" else _("Translation"))
            buttons.append(b)
        lay.addWidget(self._segment(buttons))
        for k, b in zip(keys, buttons):
            b.setChecked(k == self.view)

    def rebuild_subtitle_options(self):
        """The subtitles that can go into the picture: none, the original, each translation."""
        if not self.project:
            return
        video = self.project["type"] == "video"
        wanted = self._project_burn or self.subs.currentData() or self.cfg.get("burn", "none")
        self._project_burn = None
        self.subs.blockSignals(True)
        self.subs.clear()
        self.subs.addItem(_("None"), "none")
        for k in ["src"] + sorted(k for k in self.texts if k != "src"):
            self.subs.addItem(_("In the picture: %1", lang_label(self.src_lang if k == "src" else k)), k)
        i = self.subs.findData(wanted)
        self.subs.setCurrentIndex(i if i >= 0 else 0)
        self.subs.blockSignals(False)
        self.subs.setVisible(video)
        self.l_subs.setVisible(video)
        self.caption_style.setVisible(video)
        self.refresh_overlay()

    def remember_output(self):
        if self.subs.currentData():
            self.cfg["burn"] = self.subs.currentData()
        self.cfg["srt_files"] = self.srt_files.isChecked()
        self.cfg["frame"], self.cfg["sound"] = self.frame.currentData() or "as_is", self.sound.currentData() or "as_is"
        self.cfg["caption_style"] = self.caption_style.currentData() or "subtitles"
        self.caption_style.setEnabled((self.subs.currentData() or "none") != "none")
        save_config(self.cfg)
        self.refresh_overlay()

    def refresh_frame_option(self):
        """The square frame concerns the picture: greyed when the sound alone is produced."""
        video = self.format.currentData() == "mp4" and bool(self.project) and bool(self.tokens)
        self.frame.setEnabled(video)
        self.l_frame.setEnabled(video)
        self.refresh_between()

    def toolkit_for_sound(self):
        """The toolkit folder for finaliser.py: the one found, or asked for in a small dialog;
        None when the user gives up."""
        where = toolkit_dir(self.cfg)
        if where and os.path.isfile(os.path.join(where, "finaliser.py")):
            return where
        dlg = QtWidgets.QDialog(self)
        dlg.setWindowTitle(_("Improve the sound"))
        dlg.setMinimumWidth(620)
        v = QtWidgets.QVBoxLayout(dlg)
        v.setContentsMargins(18, 16, 18, 14)
        v.setSpacing(10)
        folder = self._toolkit_row(dlg, v, _("The traduction toolkit improves the sound (finaliser.py). It was not found: give its folder, or install it from %1.", TOOLKIT_URL), force=True)
        error = QtWidgets.QLabel("")
        error.setObjectName("danger")
        error.setWordWrap(True)
        v.addWidget(error)
        buttons = QtWidgets.QHBoxLayout()
        buttons.addStretch(1)
        buttons.addWidget(self._btn(_("Cancel"), dlg.reject))
        go = self._btn(_("Continue"), None, kind="strong")
        buttons.addWidget(go)
        v.addLayout(buttons)
        chosen = []

        def accept():
            where = self._toolkit_from(folder, error, "finaliser.py")
            if not where:
                return
            save_config(self.cfg)
            chosen.append(where)
            dlg.accept()
        go.clicked.connect(accept)
        dlg.exec_()
        return chosen[0] if chosen else None

    def show_project_name(self):
        name = Path(self.project_file).name if self.project_file else ""
        self.a_detail.setText(self.detail + (" · " + name if name else "") + self.heard_line())

    def heard_line(self):
        """The language heard in the recording, beside its name: « · language heard: English »,
        and the language chosen when the person kept another one."""
        if not self.project or (self.texts.get("src") or {}).get("origin") != "transcription":
            return ""
        saved = read_json(Path(self.project["dir"]) / "transcription.json", {}) or {}
        heard, used = saved.get("heard", ""), saved.get("language", "")
        if not heard:
            return ""
        if used and used != heard:
            return " · " + _("language heard: %1 — chosen: %2", spoken_name(heard), spoken_name(used))
        return " · " + _("language heard: %1", spoken_name(heard))

    # ---- the translation (traduire.py, through the toolkit's Python) ----
    def _toolkit_row(self, dlg, v, message=None, force=False):
        """When the toolkit is not found: the message and a field for its folder, in a dialog.
        Returns the field, or None when the toolkit is there (unless `force`)."""
        if toolkit_dir(self.cfg) and not force:
            return None
        lab = QtWidgets.QLabel(message or _("The traduction toolkit does the translation (traduire.py). It was not found: give its folder, or install it from %1.", TOOLKIT_URL))
        lab.setObjectName("danger")
        lab.setWordWrap(True)
        v.addWidget(lab)
        row = QtWidgets.QHBoxLayout()
        folder = QtWidgets.QLineEdit(self.cfg.get("toolkit_dir") or "")
        folder.setPlaceholderText(_("Folder of the traduction toolkit"))
        row.addWidget(folder, 1)

        def browse():
            d = QtWidgets.QFileDialog.getExistingDirectory(dlg, _("Folder of the traduction toolkit"), folder.text() or os.path.expanduser("~"))
            if d:
                folder.setText(d)
        row.addWidget(self._btn(_("Browse…"), browse))
        v.addLayout(row)
        status = QtWidgets.QLabel("")
        status.setObjectName("muted")
        status.setWordWrap(True)
        here = self._btn(_("Install it here (download, a few MB)"), None, kind="strong")

        def install():
            here.setEnabled(False)
            status.setText(_("Downloading the traduction toolkit…"))
            box, task = {}, {"cancelled": False}
            cancel_conn = dlg.finished.connect(lambda _r: task.update(cancelled=True))

            def run():
                try:
                    box["where"] = install_toolkit(lambda t: None, task)
                except Cancelled:
                    box["cancelled"] = True
                except Exception as ex:        # noqa: BLE001
                    box["error"] = str(ex)[:300]
                finally:
                    box["done"] = True
            threading.Thread(target=run, daemon=True).start()
            poll = QtCore.QTimer(dlg)

            def check():
                if not box.get("done"):
                    return
                poll.stop()
                try:
                    dlg.finished.disconnect(cancel_conn)
                except TypeError:
                    pass
                if task.get("cancelled") or box.get("cancelled"):
                    return
                if "where" in box:
                    folder.setText(box["where"])
                    self.cfg["toolkit_dir"] = box["where"]
                    save_config(self.cfg)
                    status.setText(_("Installed in %1. Its libraries will be installed by the app when a feature needs them.", box["where"]))
                else:
                    status.setText(_("The download failed: %1", box.get("error", "")))
                    here.setEnabled(True)
            poll.timeout.connect(check)
            poll.start(50)
        here.clicked.connect(install)
        row2 = QtWidgets.QHBoxLayout()
        row2.addWidget(here)
        row2.addWidget(status, 1)
        v.addLayout(row2)
        return folder

    def _toolkit_from(self, folder, error, needs="traduire.py"):
        """The toolkit folder a dialog settled on, or None after the error is shown."""
        where = toolkit_dir(self.cfg)
        if folder is not None:
            where = folder.text().strip()
            if not os.path.isfile(os.path.join(where, needs)):
                error.setText(_("traduire.py is not in this folder.") if needs == "traduire.py" else _("finaliser.py is not in this folder."))
                return None
            self.cfg["toolkit_dir"] = where
        return where

    def _llm_rows(self, g, row, label):
        """Two fields of a dialog: who does the work, the model on this computer (Ollama) or
        Claude, and which Ollama model. Returns the two widgets."""
        llm = QtWidgets.QComboBox()
        llm.addItem(_("On this computer (Ollama)"), "local")
        llm.addItem(_("Claude Code (your own plan)") + " · " + _("recommended"), "claude_code")
        llm.addItem(_("Claude (API key)") + " · " + LLM_CLAUDE_MODEL, "claude")
        llm.setCurrentIndex(max(0, llm.findData(self.cfg.get("llm") or "claude_code")))
        model = QtWidgets.QLineEdit(self.cfg.get("ollama_model") or LLM_LOCAL_MODEL)
        model.setPlaceholderText(LLM_LOCAL_MODEL)
        llm.currentIndexChanged.connect(lambda i: model.setEnabled(i == 0))
        model.setEnabled(llm.currentIndex() == 0)
        for col, (text, w) in enumerate(((label, llm), (_("Ollama model"), model))):
            lab = QtWidgets.QLabel(text)
            lab.setObjectName("label")
            g.addWidget(lab, row, col)
            g.addWidget(w, row + 1, col)
        # the Anthropic key, kept in the app's settings (1.7.0): no environment variable to set
        key_lab = QtWidgets.QLabel(_("Anthropic API key"))
        key_lab.setObjectName("label")
        key = QtWidgets.QLineEdit(self.cfg.get("anthropic_key") or os.environ.get("ANTHROPIC_API_KEY") or "")
        key.setEchoMode(QtWidgets.QLineEdit.Password)
        key.setPlaceholderText("sk-ant-…")
        g.addWidget(key_lab, row + 2, 0, 1, 2)
        g.addWidget(key, row + 3, 0, 1, 2)

        hint = QtWidgets.QLabel("")
        hint.setObjectName("muted")
        hint.setWordWrap(True)
        g.addWidget(hint, row + 4, 0, 1, 2)

        def show_key(i):
            kind = llm.itemData(i)
            key_lab.setVisible(kind == "claude")
            key.setVisible(kind == "claude")
            if kind == "claude_code":
                exe = find_claude(quick=True)
                hint.setText(_("Claude Code found: %1", exe) if exe else _("Claude Code is not installed: « Getting started » on the home page installs it."))
            elif kind == "local":
                hint.setText(_("Ollama answers.") if ollama_answers(OLLAMA_URL) else _("Ollama does not answer: « Getting started » on the home page sets it up."))
            else:
                hint.setText("")
            hint.setVisible(bool(hint.text()))
        llm.currentIndexChanged.connect(show_key)
        show_key(llm.currentIndex())
        return llm, model, key

    def anthropic_key(self):
        return self.cfg.get("anthropic_key") or os.environ.get("ANTHROPIC_API_KEY") or ""

    def ask_translate(self):
        if not self.project or self.thread or not self.texts.get("src"):
            return
        dlg = QtWidgets.QDialog(self)
        dlg.setWindowTitle(_("Translate…"))
        dlg.setMinimumWidth(660)
        v = QtWidgets.QVBoxLayout(dlg)
        v.setContentsMargins(18, 16, 18, 14)
        v.setSpacing(10)
        folder = self._toolkit_row(dlg, v)
        g = QtWidgets.QGridLayout()
        g.setHorizontalSpacing(10)
        g.setVerticalSpacing(6)
        langs = [(c, n) for c, n in LANGUAGES if c]
        src = QtWidgets.QComboBox()
        tgt = QtWidgets.QComboBox()
        for code, name in langs:
            src.addItem(name, code)
            tgt.addItem(name, code)
        src_code = self.src_lang or self.h_lang.currentData() or "en"
        src.setCurrentIndex(max(0, src.findData(src_code)))
        tgt_code = self.cfg.get("target_lang", "fr")
        if tgt_code == src_code:
            tgt_code = "en" if src_code != "en" else "fr"
        tgt.setCurrentIndex(max(0, tgt.findData(tgt_code)))
        for col, (label, w) in enumerate(((_("From"), src), (_("Into"), tgt))):
            lab = QtWidgets.QLabel(label)
            lab.setObjectName("label")
            g.addWidget(lab, 0, col)
            g.addWidget(w, 1, col)
        llm, model, key = self._llm_rows(g, 2, _("Translation by"))
        v.addLayout(g)
        context = QtWidgets.QPlainTextEdit()
        context.setPlaceholderText(_("Context for the translator: names, subject, register (optional)"))
        context.setFixedHeight(70)
        v.addWidget(context)
        review = QtWidgets.QCheckBox(_("Proofreading pass (a second reading by the model)"))
        review.setChecked(bool(self.cfg.get("review", True)))
        v.addWidget(review)
        # with the local model, the analysis pass can still go to Claude (traduire.py's "auto"): said and chosen here
        analysis = QtWidgets.QCheckBox(_("Analysis of the content (names, glossary) by Claude rather than the local model"))
        analysis.setChecked(bool(self.cfg.get("analysis_by_claude", False)))
        analysis.setVisible(llm.currentData() == "local" and bool(self.anthropic_key() or find_claude(quick=True)))
        llm.currentIndexChanged.connect(lambda i: analysis.setVisible(i == 0 and bool(self.anthropic_key() or key.text().strip() or find_claude(quick=True))))
        v.addWidget(analysis)
        error = QtWidgets.QLabel("")
        error.setObjectName("danger")
        error.setWordWrap(True)
        v.addWidget(error)
        buttons = QtWidgets.QHBoxLayout()
        buttons.addStretch(1)
        buttons.addWidget(self._btn(_("Cancel"), dlg.reject))
        go = self._btn(_("Translate…").rstrip("…"), None, kind="strong")
        buttons.addWidget(go)
        v.addLayout(buttons)

        def accept():
            where = self._toolkit_from(folder, error)
            if not where:
                return
            if src.currentData() == tgt.currentData():
                error.setText(_("Same as the source language."))
                return
            self.cfg["anthropic_key"] = key.text().strip()
            if llm.currentData() == "claude" and not self.anthropic_key():
                error.setText(_("Give an Anthropic API key."))
                return
            if llm.currentData() == "claude_code" and not find_claude(quick=True):
                error.setText(_("Claude Code is not installed: « Getting started » on the home page installs it."))
                return
            self.cfg["llm"], self.cfg["ollama_model"], self.cfg["llm_chosen"] = llm.currentData(), model.text().strip() or LLM_LOCAL_MODEL, True
            self.cfg["review"], self.cfg["target_lang"] = review.isChecked(), tgt.currentData()
            self.cfg["analysis_by_claude"] = analysis.isChecked()
            save_config(self.cfg)
            dlg.accept()
            self.start_translation(where, src.currentData(), tgt.currentData(), llm.currentData(), self.cfg["ollama_model"],
                                   context.toPlainText().strip(), review.isChecked(), analysis.isVisible() and analysis.isChecked())
        go.clicked.connect(accept)
        dlg.exec_()

    def start_translation(self, tk, src, tgt, llm, model, context, review, analysis_by_claude=False):
        d = Path(self.project["dir"])
        segments = segments_from_tokens(self.texts["src"]["tokens"])
        if not segments:
            return
        if llm == "local" and not self.memory_ok(ollama_need_mb(OLLAMA_URL, model)):
            return
        duration = self.project["duration"]
        job = {"task": "translate", "toolkit": tk, "segments": segments, "source_lang": src, "target_lang": tgt,
               "llm": llm, "ollama_model": model, "ollama_url": OLLAMA_URL, "claude_model": LLM_CLAUDE_MODEL,
               "context": context, "review": review, "analysis_by_claude": analysis_by_claude, **claude_job(self.cfg, llm)}
        # the passes of traduire.py, where each one starts on the gauge, and who does it
        who = model_label(llm, model)
        steps = [("analysis", 0.02, _("Analysing the text…") + " · " + (model_label("claude") if analysis_by_claude else who)),
                 ("translate", 0.08, _("Translating…") + " · " + who), ("review", 0.62, _("Proofreading…") + " · " + who),
                 ("consistency", 0.86, _("Checking the consistency…") + " · " + who), ("glossary", 0.94, _("Checking the glossary…") + " · " + who)]
        self.task = {"cancelled": False, "proc": None, "page": True}
        task = self.task

        def work(w):
            if llm == "local" and not ollama_answers(OLLAMA_URL):
                raise RuntimeError(_("Ollama does not answer at %1.", OLLAMA_URL))
            state = {"base": 0.0, "next": 0.08, "text": ""}

            def on_message(msg):
                if "step" in msg:
                    for k, (name, base, text) in enumerate(steps):
                        if name == msg["step"]:
                            state.update(base=base, text=text, next=steps[k + 1][1] if k + 1 < len(steps) else 1.0)
                            w.progress.emit(base, text)
                elif "line" in msg:
                    m = re.search(r"Chunk (\d+)/(\d+)", msg["line"])
                    if m:
                        i, n = int(m.group(1)), int(m.group(2))
                        w.progress.emit(state["base"] + (state["next"] - state["base"]) * (i - 1) / max(n, 1),
                                        state["text"] + "  " + _("Translating… %1 of %2", i, n).split("…")[-1].strip())
            needs = TOOLKIT_PACKAGES["claude"] if (llm == "claude" or (analysis_by_claude and job["claude_kind"] == "claude")) else []
            py = prepare_toolkit_python(needs, lambda t: w.progress.emit(0.0, t), task)
            result = run_bridge(task, job, d, on_message, python=py, env_extra=claude_env(self.cfg))
            tokens = tokens_from_translation(result["segments"], duration)
            if not any(t[0] for t in tokens):
                raise RuntimeError(_("The translation came back empty."))
            return {"language": tgt, "source_language": src, "segments": result["segments"], "analysis": result.get("analysis"),
                    "tokens": tokens, "llm": llm if llm in ("claude", "claude_code") else "ollama " + model, "date": time.strftime("%Y-%m-%d %H:%M")}

        def done(tr):
            self.task = None
            self.p_cancel.hide()
            write_json(d / f"translation-{tgt}.json", tr)
            self.forget_cues(tgt)
            self.texts[tgt] = {"tokens": tr["tokens"], "origin": "translation", "estimated": True, "language": tgt}
            if not self.src_lang:
                # subtitles carry no language: the one given for the translation names the original from now on
                self.src_lang = src
                self.texts["src"]["language"] = src
                saved = read_json(d / "transcription.json", {}) or {}
                if saved.get("tokens"):
                    saved["language"] = src
                    write_json(d / "transcription.json", saved)
            self.show_view(tgt)
            self.say(_("Translated: %1 words", sum(1 for t in tr["tokens"] if t[0] is not None)))

        def failed(msg):
            self.task = None
            self.p_cancel.hide()
            self.page_stack.setCurrentWidget(self.page_box)
            self.enable(True)
            self.on_selection()
            self.say(_("The translation failed: %1", msg) if msg else _("Cancelled."))
        self.wait(_("Translating into %1…", lang_label(tgt)), steps[0][2])
        self.p_cancel.show()
        self.enable(False)
        self.run_in_background(work, done, failed)

    # ---- the subtitles of the whole file (the text on the page) ----
    def save_srt(self):
        if not self.tokens or not self.project or self.thread:
            return
        self.editor.commit_active()
        src = Path(self.project["source"])
        code = self.view_code()
        out, _f = QtWidgets.QFileDialog.getSaveFileName(self, _("Save the subtitles"), str(src.with_name(f"{src.stem}.{code or 'src'}.srt")), _("Subtitles (*.srt)"))
        if not out:
            return
        tokens, tk, d = list(self.tokens), toolkit_dir(self.cfg), Path(self.project["dir"])
        stored = self.cues.get(self.view)
        task = {"cancelled": False, "proc": None}
        self.task = task

        def work(w):
            cues = sorted(stored["cues"]) if stored else make_cues(tokens, code, tk, task, d)
            with open(out, "w", encoding="utf-8") as f:
                f.write(srt_text(cues))
            return out

        def done(p):
            self.task = None
            self.say(_("Subtitles saved: %1", p))

        def failed(msg):
            self.task = None
            self.say(msg or _("Cancelled."))
        self.say(_("Making the subtitles…"))
        self.run_in_background(work, done, failed)

    # ---- project files: the same video, one file per edit ----
    def install_project(self, d, project):
        """What a project file holds goes into the project folder, in place of what was there."""
        write_json(d / "transcription.json", project["transcription"])
        for f in d.glob("translation-*.json"):
            f.unlink()
        for k, tr in (project.get("translations") or {}).items():
            if tr and tr.get("tokens"):
                write_json(d / f"translation-{k}.json", tr)
        for f in d.glob("cues-*.json"):
            f.unlink()
        for k, c in (project.get("cues") or {}).items():
            if c and isinstance(c.get("cues"), list):
                write_json(d / f"cues-{k}.json", c)
        if isinstance(project.get("ads"), dict):
            write_json(d / "ads.json", project["ads"])
        sel = dict(project.get("selection") or {})
        sel.pop("times", None)
        write_json(d / "selection.json", sel)
        if sel.get("between") in ("straight", "fade"):
            self.between = sel["between"]
            self.b_straight.setChecked(self.between == "straight")
            self.b_black.setChecked(self.between == "fade")
        out = project.get("output") or {}
        if "burn" in out:
            self._project_burn = out["burn"]
        if "srt_files" in out:
            self.srt_files.blockSignals(True)
            self.srt_files.setChecked(bool(out["srt_files"]))
            self.srt_files.blockSignals(False)
        for key, combo in (("frame", self.frame), ("sound", self.sound), ("caption_style", self.caption_style)):
            if out.get(key) and combo.findData(out[key]) >= 0:
                combo.blockSignals(True)
                combo.setCurrentIndex(combo.findData(out[key]))
                combo.blockSignals(False)

    def save_project(self, ask=False):
        if not self.project or not self.tokens or self.thread:
            return
        self.editor.commit_active()
        path = self.project_file
        if ask or not path:
            src = Path(self.project["source"])
            path, _f = QtWidgets.QFileDialog.getSaveFileName(self, _("Save the project"), path or str(src.with_name(src.stem + PROJECT_EXT)), _("Project (*.rve.json)"))
            if not path:
                return
            if not path.endswith(".json"):
                path += PROJECT_EXT
        d = Path(self.project["dir"])
        clean = clean_ranges(self.page.ranges(), len(self.tokens))
        data = {"app": APP, "version": 1, "saved": time.strftime("%Y-%m-%d %H:%M"),
                "source": self.project["source"], "source_name": Path(self.project["source"]).name,
                "type": self.project["type"], "duration": self.project["duration"],
                "transcription": read_json(d / "transcription.json"),
                "translations": {k: read_json(d / f"translation-{k}.json") for k in self.texts if k != "src"},
                "cues": {k: c for k, c in self.cues.items() if k == "src" or k in self.texts},
                "ads": self.ads,
                "selection": {"view": self.view, "ranges": [list(p) for p in clean], "mode": self.mode_value,
                              "struck": self.page.struck_ranges() if self.mode_value == "keep" else [],
                              "between": self.between},
                "output": {"format": self.format.currentData(), "burn": self.subs.currentData() or "none", "srt_files": self.srt_files.isChecked(),
                           "frame": self.frame.currentData() or "as_is", "sound": self.sound.currentData() or "as_is",
                           "caption_style": self.caption_style.currentData() or "subtitles"}}
        try:
            write_json(path, data)
        except OSError as ex:
            self.say(str(ex))
            return
        self.project_file = path
        self.show_project_name()
        self.say(_("Project saved: %1", path))

    def ask_project(self):
        if self.thread:
            return
        start = self.cfg.get("last_dir") or os.path.expanduser("~")
        path, _f = QtWidgets.QFileDialog.getOpenFileName(self, _("Open a project"), start, _("Project (*.rve.json)"))
        if path:
            self.open_project_file(path)

    def open_project_file(self, path):
        if self.thread:
            return
        data = read_json(path)
        if not isinstance(data, dict) or data.get("app") != APP or not (data.get("transcription") or {}).get("tokens"):
            self.say(_("This is not a project file."))
            return
        source = data.get("source") or ""
        if not os.path.isfile(source):
            beside = Path(path).with_name(data.get("source_name") or "")
            if data.get("source_name") and beside.is_file():
                source = str(beside)
            else:
                self.say(_("The file of this project was not found: %1", source))
                return
        self.open_source(source, None, project=data)
        if self.project and os.path.abspath(self.project["source"]) == os.path.abspath(source):
            self.project_file = path
            self.show_project_name()

    # ---- passages that look like ads: proposed, never cut until the user says so ----
    def _build_ads_bar(self):
        bar = QtWidgets.QWidget()
        bar.setObjectName("adsbar")
        v = QtWidgets.QVBoxLayout(bar)
        v.setContentsMargins(20, 10, 20, 10)
        v.setSpacing(6)
        row = QtWidgets.QHBoxLayout()
        row.setSpacing(8)
        tb = QtWidgets.QVBoxLayout()
        tb.setSpacing(1)
        self.ads_title = QtWidgets.QLabel("")
        self.ads_title.setObjectName("adsTitle")
        tb.addWidget(self.ads_title)
        sub = QtWidgets.QLabel(_("Proposed, not cut: tinted and underlined with dots on the page."))
        sub.setObjectName("adsMuted")
        sub.setWordWrap(True)
        tb.addWidget(sub)
        row.addLayout(tb, 1)
        b = self._btn(_("Cut them all"), self.ads_cut_all, tip=_("Every proposed passage is cut. Undo puts them back."))
        b.setProperty("kind", "adcut")
        row.addWidget(b)
        self.b_ads_review = self._btn(_("Review"), self.ads_toggle_review, tip=_("One line per passage, to cut it or keep it"))
        row.addWidget(self.b_ads_review)
        row.addWidget(self._btn(_("Dismiss"), self.ads_dismiss_all, tip=_("These passages stay in the edit and are no longer proposed.")))
        v.addLayout(row)
        self.ads_list = QtWidgets.QScrollArea()
        self.ads_list.setWidgetResizable(True)
        self.ads_list.setFrameShape(QtWidgets.QFrame.NoFrame)
        self.ads_list.hide()
        v.addWidget(self.ads_list)
        bar.hide()
        self.ads_bar = bar
        return bar

    def ad_label(self, item):
        if item["source"] == "text":
            return _("Looks like an ad")
        return {"selfpromo": _("Self-promotion (SponsorBlock)"),
                "interaction": _("Reminder to subscribe (SponsorBlock)")}.get(item["category"], _("Sponsor (SponsorBlock)"))

    def set_sponsorblock(self, on):
        self.cfg["sponsorblock"] = bool(on)
        save_config(self.cfg)

    def save_ads(self):
        if self.project:
            write_json(Path(self.project["dir"]) / "ads.json", self.ads)

    def start_sponsorblock(self):
        """SponsorBlock asked in the background for a YouTube video; nothing is said when it cannot answer."""
        vid = self.ads.get("video")
        if not self.project or not vid or not self.cfg.get("sponsorblock", True):
            return
        d = self.project["dir"]

        def work():
            segments = fetch_sponsorblock(vid)
            if segments is not None:
                self.sponsorblock_ready.emit(d, segments)
        threading.Thread(target=work, daemon=True).start()

    def on_sponsorblock(self, d, segments):
        here = bool(self.project and self.project["dir"] == d)
        ads = self.ads if here else (read_json(Path(d) / "ads.json", {}) or {})
        ads["sponsorblock"] = segments
        ads["checked"] = time.strftime("%Y-%m-%d %H:%M")
        write_json(Path(d) / "ads.json", ads)
        if here:
            self.refresh_ads()

    def refresh_ads(self):
        """The proposals on the page and in the bar: SponsorBlock's and the text's, less those dismissed
        and those already cut."""
        items = []
        if self.project and self.tokens and len(self.page.sel) == len(self.tokens):
            props = ad_proposals(self.ads.get("sponsorblock") or [], self.ad_text_times, self.ads.get("dismissed") or [])
            items = [(x, a, b) for x, a, b in ad_ranges(self.tokens, props) if not is_cut(self.page.sel, self.mode_value, a, b)]
        self.ad_items = items
        self.page.set_proposed([(a, b, self.ad_label(x)) for x, a, b in items])
        self.fill_ads_bar()

    def fill_ads_bar(self):
        items = self.ad_items
        self.ads_bar.setVisible(bool(items) and not self.reading)
        if not items:
            self.ads_open = False
            return
        n = len(items)
        self.ads_title.setText(_("%1 passages look like ads", n) if n > 1 else _("1 passage looks like an ad"))
        self.b_ads_review.setText(_("Hide the list") if self.ads_open else _("Review"))
        self.ads_list.setVisible(self.ads_open)
        if not self.ads_open:
            return
        inner = QtWidgets.QWidget()
        lv = QtWidgets.QVBoxLayout(inner)
        lv.setContentsMargins(0, 4, 0, 0)
        lv.setSpacing(4)
        for x, a, b in items:
            row = QtWidgets.QHBoxLayout()
            row.setSpacing(8)
            t0, t1 = self.tokens[a][1], self.tokens[b][2]
            when = self._btn(stamp(t0) + "–" + stamp(t1), lambda _c=False, a=a: self.ad_show(a), tip=_("Show it on the page and play it"))
            when.setProperty("kind", "adtime")
            row.addWidget(when, 0, QtCore.Qt.AlignTop)
            tv = QtWidgets.QVBoxLayout()
            tv.setSpacing(0)
            src = QtWidgets.QLabel(self.ad_label(x))
            src.setObjectName("adsSource")
            tv.addWidget(src)
            words = [self.tokens[i][0] for i in range(a, b + 1) if self.tokens[i][0] is not None]
            text = " ".join(words[:18]) + (" …" if len(words) > 18 else "")
            ex = QtWidgets.QLabel(text or _("Without words"))
            ex.setWordWrap(True)
            tv.addWidget(ex)
            row.addLayout(tv, 1)
            cut = self._btn(_("Cut"), lambda _c=False, k=x["key"]: self.ad_accept(k), tip=_("Cut this passage"))
            cut.setProperty("kind", "adcut")
            row.addWidget(cut, 0, QtCore.Qt.AlignTop)
            row.addWidget(self._btn(_("Keep"), lambda _c=False, k=x["key"]: self.ad_reject(k), tip=_("This passage stays in the edit and is no longer proposed.")), 0, QtCore.Qt.AlignTop)
            lv.addLayout(row)
        self.ads_list.setWidget(inner)
        self.ads_list.setFixedHeight(min(230, inner.sizeHint().height() + 2))

    def ads_toggle_review(self):
        self.ads_open = not self.ads_open
        self.fill_ads_bar()

    def ads_cut_all(self):
        if self.ad_items:
            self.page.cut_passages([(a, b) for _x, a, b in self.ad_items])

    def ads_dismiss_all(self):
        self.ads.setdefault("dismissed", []).extend(x["key"] for x, _a, _b in self.ad_items)
        self.save_ads()
        self.refresh_ads()

    def ad_accept(self, key):
        for x, a, b in self.ad_items:
            if x["key"] == key:
                self.page.cut_passages([(a, b)])
                return

    def ad_reject(self, key):
        self.ads.setdefault("dismissed", []).append(key)
        self.save_ads()
        self.refresh_ads()

    def ad_show(self, a):
        if self.page.spans[a]:
            cur = QtGui.QTextCursor(self.page.document())
            cur.setPosition(self.page.spans[a][0])
            self.page.setTextCursor(cur)
            self.page.ensureCursorVisible()
        self.go(self.tokens[a][1], True)

    # ---- the subtitle editor ----
    def undo(self):
        (self.editor if self.subs_mode else self.page).undo()

    def redo(self):
        (self.editor if self.subs_mode else self.page).redo()

    def update_undo_buttons(self):
        who = self.editor if self.subs_mode else self.page
        self.b_undo.setEnabled(bool(who.history))
        self.b_redo.setEnabled(bool(who.future))

    def set_subtitles(self, on):
        """Subtitles: the cues of the text on the page take its place, to be read, timed and
        corrected; the picture shows the one being played. The highlighting stays."""
        if not on and self.subs_mode:
            self.editor.commit_active()
        on = bool(on) and bool(self.tokens) and self.thread is None
        if on and self.reading:
            self.set_reading(False)
        self.subs_mode = on
        self.b_subs.setChecked(on)
        self.enable(bool(self.tokens))
        if on:
            self.show_editor()
        else:
            self.page_stack.setCurrentWidget(self.page_box)
            self.refresh_overlay()
            self.update_undo_buttons()

    def show_editor(self):
        key = self.view

        def ready():
            if not self.subs_mode or key != self.view or key not in self.cues:
                return
            c = self.cues[key]
            self.editor.duration = self.project["duration"]
            self.editor.set_cues(c["cues"], self.texts["src"]["tokens"] if key != "src" else None, c.get("edited"))
            self.page_stack.setCurrentWidget(self.editor)
            self.refresh_overlay()
            self.update_undo_buttons()
            self.editor.set_current(self.player.position() / 1000.0 + 0.05)
        self.ensure_cues(key, ready)

    def ensure_cues(self, key, then, fresh=False):
        """The subtitles of a text: made once (traduire.py's re-segmentation, in the background),
        then kept in the project folder as they are left."""
        if key in self.cues and not fresh:
            then()
            return
        if self.thread or key not in self.texts:
            return
        tokens, code = list(self.texts[key]["tokens"]), (self.src_lang if key == "src" else key)
        tk, d = toolkit_dir(self.cfg), Path(self.project["dir"])
        self.task = {"cancelled": False, "proc": None, "page": True}
        task = self.task

        def work(w):
            return make_cues(tokens, code, tk, task, d)

        def back():
            self.task = None
            self.p_cancel.hide()
            self.p_gauge.setRange(0, 1000)
            self.enable(True)

        def done(cues):
            back()
            self.store_cues(key, cues, False)
            then()

        def failed(msg):
            back()
            self.set_subtitles(False)
            self.say(msg or _("Cancelled."))
        self.wait(_("Making the subtitles…"))
        self.p_gauge.setRange(0, 0)
        self.p_cancel.show()
        self.enable(False)
        self.run_in_background(work, done, failed)

    def store_cues(self, key, cues, edited):
        code = self.src_lang if key == "src" else key
        # `file`: the cues of a subtitle file the person opened, kept as long as they are not cut again from the text
        self.cues[key] = {"language": code, "cues": [list(c) for c in cues], "edited": bool(edited),
                          "file": bool(edited and (self.cues.get(key) or {}).get("file"))}
        write_json(Path(self.project["dir"]) / f"cues-{key}.json", self.cues[key])
        self.refresh_overlay()

    def forget_cues(self, key):
        self.cues.pop(key, None)
        if self.project:
            f = Path(self.project["dir"]) / f"cues-{key}.json"
            if f.exists():
                f.unlink()

    def on_cues_changed(self):
        if self.subs_mode and self.view in self.cues:
            self.store_cues(self.view, self.editor.cues(), True)
        self.update_undo_buttons()

    def recut_cues(self):
        if self.thread or not self.subs_mode:
            return
        c = self.cues.get(self.view)
        if c and c.get("edited"):
            answer = QtWidgets.QMessageBox.question(self, _("Re-cut from the text"),
                                                    _("The subtitles were edited by hand. Cut them again from the text and lose these changes?"))
            if answer != QtWidgets.QMessageBox.Yes:
                return
        elif c and c.get("file"):
            answer = QtWidgets.QMessageBox.question(self, _("Re-cut from the text"),
                                                    _("These subtitles are those of the file you opened. Cut them again from the text and lose them?"))
            if answer != QtWidgets.QMessageBox.Yes:
                return
        self.ensure_cues(self.view, self.show_editor, fresh=True)

    # the picture shows the subtitle being played: the editor's, or the one chosen for the output
    def refresh_overlay(self):
        cues = None
        if self.project and self.project["type"] == "video" and hasattr(self, "subs"):
            key = self.view if self.subs_mode else (self.subs.currentData() or "none")
            if key in self.cues:
                cues = self.cues[key]["cues"]
        self.overlay_src, self.overlay_idx = cues, -2
        self.update_overlay(self.player.position() / 1000.0 + 0.05 if hasattr(self, "player") else 0.0)

    def update_overlay(self, t):
        k = cue_at(self.overlay_src, t) if self.overlay_src else -1
        if k == self.overlay_idx:
            return
        self.overlay_idx = k
        if k < 0:
            self.overlay.hide()
            return
        self.overlay.setText(self.overlay_src[k][2])
        self.place_overlay()
        self.overlay.show()

    def place_overlay(self):
        """Where the picture is inside the black screen, the letters about as big as the burn-in
        makes them (traduire's style: 24 for a height of 288, smaller for a narrow picture)."""
        if not self.project or not hasattr(self, "overlay"):
            return
        W, H = self.screen.width(), self.screen.height()
        vid = self.project.get("video") or {}
        vw, vh = vid.get("width") or 16, vid.get("height") or 9
        scale = min(W / vw, H / vh)
        pw, ph = vw * scale, vh * scale
        px, py = (W - pw) / 2, (H - ph) / 2
        size = ph * 24 / 288
        if pw / ph < 16 / 9 - 0.05:
            size *= pw / (ph * 16 / 9)
        self.overlay.setStyleSheet(f"QLabel#overlay {{ font-size: {max(9, int(size))}px; }}")
        self.overlay.setFixedWidth(max(40, int(pw * 0.92)))
        self.overlay.adjustSize()
        self.overlay.move(int(px + (pw - self.overlay.width()) / 2), int(py + ph - self.overlay.height() - ph * 16 / 288))
        self.overlay.raise_()

    def eventFilter(self, obj, ev):
        if obj is getattr(self, "screen", None) and ev.type() == QtCore.QEvent.Resize and self.overlay.isVisible():
            self.place_overlay()
        return super().eventFilter(obj, ev)

    # the model shortens what reads too fast: traduire.py's proofreading pass on the cues
    def ask_shorten(self):
        if not self.subs_mode or self.thread or self.view not in self.cues:
            return
        cues = self.editor.cues()
        fast, chosen = self.editor.too_fast_rows(), self.editor.selected_rows()
        dlg = QtWidgets.QDialog(self)
        dlg.setWindowTitle(_("Shorten what reads too fast…").rstrip("…"))
        dlg.setMinimumWidth(520)
        v = QtWidgets.QVBoxLayout(dlg)
        v.setContentsMargins(18, 16, 18, 14)
        v.setSpacing(10)
        folder = self._toolkit_row(dlg, v)
        lab = QtWidgets.QLabel(_("The model rereads these subtitles and shortens the ones that read too fast, with the proofreading pass of traduire.py."))
        lab.setWordWrap(True)
        v.addWidget(lab)
        scope = QtWidgets.QComboBox()
        scope.addItem(_("The subtitles that read too fast (%1)", len(fast)), "fast")
        scope.addItem(_("The selected subtitles (%1)", len(chosen)), "selected")
        scope.addItem(_("All the subtitles (%1)", len(cues)), "all")
        scope.setCurrentIndex(1 if len(chosen) > 1 else 0)
        v.addWidget(scope)
        g = QtWidgets.QGridLayout()
        g.setHorizontalSpacing(10)
        g.setVerticalSpacing(6)
        llm, model, key = self._llm_rows(g, 0, _("Proofreading by"))
        v.addLayout(g)
        error = QtWidgets.QLabel("")
        error.setObjectName("danger")
        error.setWordWrap(True)
        v.addWidget(error)
        buttons = QtWidgets.QHBoxLayout()
        buttons.addStretch(1)
        buttons.addWidget(self._btn(_("Cancel"), dlg.reject))
        go = self._btn(_("Shorten"), None, kind="strong")
        buttons.addWidget(go)
        v.addLayout(buttons)

        def accept():
            where = self._toolkit_from(folder, error)
            if not where:
                return
            rows = {"fast": fast, "selected": chosen, "all": list(range(len(cues)))}[scope.currentData()]
            if not rows:
                error.setText(_("Nothing to shorten."))
                return
            self.cfg["anthropic_key"] = key.text().strip()
            if llm.currentData() == "claude" and not self.anthropic_key():
                error.setText(_("Give an Anthropic API key."))
                return
            if llm.currentData() == "claude_code" and not find_claude(quick=True):
                error.setText(_("Claude Code is not installed: « Getting started » on the home page installs it."))
                return
            self.cfg["llm"], self.cfg["ollama_model"], self.cfg["llm_chosen"] = llm.currentData(), model.text().strip() or LLM_LOCAL_MODEL, True
            save_config(self.cfg)
            dlg.accept()
            self.start_shorten(where, rows, llm.currentData(), self.cfg["ollama_model"])
        go.clicked.connect(accept)
        dlg.exec_()

    def start_shorten(self, tk, rows, llm, model):
        if llm == "local" and not self.memory_ok(ollama_need_mb(OLLAMA_URL, model)):
            return
        key, d, cues = self.view, Path(self.project["dir"]), self.editor.cues()
        src = self.src_lang or "en"
        tgt = (self.src_lang if key == "src" else key) or "en"
        scope = set(rows)
        send = sorted({r for k in rows for r in range(k - 2, k + 3) if 0 <= r < len(cues)})
        src_tokens = self.texts["src"]["tokens"]
        segments = []
        for r in send:
            a, b, text = cues[r]
            flat = " ".join(text.split())
            original = words_during(src_tokens, a, b) if key != "src" else flat
            segments.append({"index": r, "start": a, "end": b, "text": original or flat, "text_tgt": flat, "words": [], "lang": src})
        analysis = (read_json(d / f"translation-{key}.json", {}) or {}).get("analysis") if key != "src" else None
        job = {"task": "review", "toolkit": tk, "segments": segments, "source_lang": src, "target_lang": tgt,
               "llm": llm, "ollama_model": model, "ollama_url": OLLAMA_URL, "claude_model": LLM_CLAUDE_MODEL,
               "analysis": analysis or {}, "context": "", "max_cps": MAX_CPS, **claude_job(self.cfg, llm)}
        self.task = {"cancelled": False, "proc": None, "page": True}
        task = self.task

        def work(w):
            if llm == "local" and not ollama_answers(OLLAMA_URL):
                raise RuntimeError(_("Ollama does not answer at %1.", OLLAMA_URL))

            def on_message(msg):
                m = re.search(r"Fen[êe]tre (\d+)/(\d+)", msg.get("line", ""))
                if m:
                    i, n = int(m.group(1)), int(m.group(2))
                    w.progress.emit((i - 1) / max(n, 1), _("Proofreading… %1 of %2", i, n) + " · " + model_label(llm, model))
            py = prepare_toolkit_python(TOOLKIT_PACKAGES["claude"] if llm == "claude" else [], lambda t: w.progress.emit(0.0, t), task)
            result = run_bridge(task, job, d, on_message, python=py, env_extra=claude_env(self.cfg))
            changes = {}
            for s in result["segments"]:
                r, new = int(s["index"]), " ".join((s.get("text_tgt") or "").split())
                if r in scope and new and new != " ".join(cues[r][2].split()):
                    changes[r] = two_lines(new)
            return changes

        def back():
            self.task = None
            self.p_cancel.hide()
            self.enable(True)
            self.page_stack.setCurrentWidget(self.editor if self.subs_mode else self.page_box)

        def done(changes):
            back()
            if changes and self.subs_mode and self.view == key:
                self.editor.apply_texts(changes)
                self.say(_("Shortened: %1 subtitles", len(changes)))
            else:
                self.say(_("The model changed nothing."))

        def failed(msg):
            back()
            self.say(_("The shortening failed: %1", msg) if msg else _("Cancelled."))
        self.wait(_("Proofreading…"), model_label(llm, model))
        self.p_gauge.setValue(0)
        self.p_cancel.show()
        self.enable(False)
        self.run_in_background(work, done, failed)

    # ---- the selection and the cuts ----
    def set_between(self, value):
        self.between = value
        self.b_straight.setChecked(value == "straight")
        self.b_black.setChecked(value == "fade")
        self.cfg["between"] = value
        save_config(self.cfg)
        self.on_selection()

    def refresh_between(self):
        """The choice for the joins between passages: only where there are such joins."""
        video = self.format.currentData() == "mp4" and bool(self.project) and self.project.get("type") == "video"
        self.b_black.setText(_("Fade to black") if video else _("Fade"))
        self.between_box.setVisible(self.mode_value == "keep" and any(c.get("passage") for c in self.cuts))

    def choose_tool(self, tool):
        self.page.tool = tool
        self.b_highlight.setChecked(tool == "highlight")
        self.b_strike.setChecked(tool == "strike")
        self.b_erase.setChecked(tool == "erase")

    def set_mode(self, mode, quiet=False):
        self.mode_value = mode
        self.b_keep.setChecked(mode == "keep")
        self.b_cut.setChecked(mode == "cut")
        self.b_silences.setVisible(mode == "cut")
        # the second pen only makes sense over what is kept
        self.b_strike.setVisible(mode == "keep")
        if mode == "cut" and self.page.tool == "strike":
            self.choose_tool("highlight")
        self.page.set_mode(mode, push_undo=not quiet)
        if not quiet:
            self.on_selection()

    def on_selection(self):
        self.update_undo_buttons()
        if not self.project or not self.tokens:
            self.update_summary()
            return
        d = Path(self.project["dir"])
        ranges = self.page.ranges()
        mode = self.mode_value
        struck = self.page.struck_ranges() if mode == "keep" else []
        if not self._loading_view:
            self.selection_origin = (self.view, [list(r) for r in ranges], [list(r) for r in struck])
        write_json(d / "selection.json", {"ranges": ranges, "struck": struck, "mode": mode, "view": self.view, "between": self.between})
        if mode == "cut" and not clean_ranges(ranges, len(self.tokens)):
            self.cuts = []
        else:
            self.cuts = compute_cuts(d / "audio16k.wav", self.tokens, ranges, SOUND_FADE, self.project["duration"],
                                     inverse=(mode == "cut"), estimated=self.estimated,
                                     removed=(self.page.sel == STRUCK) if struck else None,
                                     passage_fade=PASSAGE_FADE if self.between == "fade" else 0.0,
                                     bounds=load_bounds(d, self.tokens, self.src_lang) if self.align_language() else None)
        self.refresh_between()
        self.stop_preview()
        self.update_summary()
        self.refresh_ads()

    def align_language(self):
        """The language whose model places the words at the cuts, None when there is none to use."""
        if self.view != "src" or self.src_lang not in ALIGN_MODELS or not self.project or self.project.get("type") is None:
            return None
        return self.src_lang

    def update_summary(self):
        self.passages.clear()
        self.b_produce.setEnabled(bool(self.cuts) and self.thread is None)
        self.b_preview.setEnabled(bool(self.cuts) and self.thread is None)
        mode = self.mode_value
        if not self.tokens:
            self.l_big.setText("—")
            self.l_small.setText("")
            self.hint.setText("")
            self.list_stack.setCurrentWidget(self.hint)
            self.b_clear.setEnabled(False)
            return
        ranges = self.page.ranges()
        total = self.project["duration"]
        free = sum(1 for i, t in enumerate(self.tokens) if t[0] is None and not self.page.sel[i])
        self.b_silences.setText(_("Strike the %1 silences", free) if free > 1 else _("Strike the silence"))
        self.b_silences.setEnabled(free > 0)
        self.b_clear.setEnabled(bool(ranges))
        if not ranges:
            self.l_big.setText(_("Nothing struck") if mode == "cut" else _("Nothing highlighted"))
            self.l_small.setText("")
            self.hint.setText((_("Drag over the text to strike what you remove: the edit keeps all the rest.") if mode == "cut"
                               else _("Drag over the text to highlight what you keep.") + " "
                               + _("To take a word or a passage out of what you keep, strike it out with the other pen.")) + " "
                              + _("A click on a word plays from there. A click on a passage without words marks it. A double click takes the whole sentence. For a long passage, click its first word, then its last one with Shift held."))
            self.list_stack.setCurrentWidget(self.hint)
            return
        self.list_stack.setCurrentWidget(self.passages)
        kept = sum(c["f"] - c["d"] for c in self.cuts)
        n = len(self.cuts)
        if mode != "cut":
            self.l_big.setText(_("Edit of %1", plain(kept)))
            self.l_small.setText((_("%1 passages", n) if n != 1 else _("%1 passage", n)) + " " + _("out of %1", plain(total)))
            for c in self.cuts:
                self._add_passage(c["range"][0], c["range"][1], c["d"], c["f"] - c["d"])
        else:
            self.l_big.setText(_("Edit of %1", plain(kept)) if n else _("Nothing is left"))
            self.l_small.setText((_("%1 cuts", len(ranges)) if len(ranges) != 1 else _("%1 cut", len(ranges))) + " · "
                                 + _("%1 less out of %2", plain(max(0.0, total - kept)), plain(total)))
            for a, b in ranges:
                self._add_passage(a, b, self.tokens[a][1], self.tokens[b][2] - self.tokens[a][1])

    def _add_passage(self, a, b, t, dur):
        words = [self.tokens[i][0] for i in range(a, b + 1) if self.tokens[i][0] is not None][:30]
        text = " ".join(words) or _("Without words")
        item = QtWidgets.QListWidgetItem()
        item.setData(QtCore.Qt.UserRole, (a, b, t))
        item.setData(QtCore.Qt.UserRole + 1, (t, dur, text, False))
        self.passages.addItem(item)

    def drop_passage(self, row):
        item = self.passages.item(row)
        if item:
            a, b, _t = item.data(QtCore.Qt.UserRole)
            self.page.change(a, b, 0)

    def go_passage(self, row):
        item = self.passages.item(row)
        if not item:
            return
        a, b, t = item.data(QtCore.Qt.UserRole)
        if self.page.spans[a]:
            cur = QtGui.QTextCursor(self.page.document())
            cur.setPosition(self.page.spans[a][0])
            self.page.setTextCursor(cur)
            self.page.ensureCursorVisible()
        self.go(t, None)

    # ---- playing ----
    def toggle_play(self):
        if not self.project:
            return
        if self.player.state() == QMediaPlayer.PlayingState:
            self.player.pause()
        else:
            self.player.play()

    def update_play_button(self):
        self.b_play.setText("❚❚" if self.player.state() == QMediaPlayer.PlayingState else "▶")

    def go(self, t, play):
        if not self.project:
            return
        self.stop_preview()
        self.wanted_seek = True
        self.player.setPosition(int(max(0.0, t) * 1000))
        if play:
            self.player.play()

    def on_media_error(self, _err):
        if self.media_ok:
            self.media_ok = False
            self.say(_("The sound of this file cannot be played here, the text still works and the export too."))

    def on_position(self, ms):
        if not self.slider.isSliderDown():
            self.slider.setValue(int(ms))
        self.time_label.setText(plain(ms / 1000.0) + " / " + plain(self.project["duration"] if self.project else 0))
        self.page.set_current(ms / 1000.0 + 0.05)
        if self.subs_mode:
            self.editor.set_current(ms / 1000.0 + 0.05)
        self.update_overlay(ms / 1000.0 + 0.05)

    def tick(self):
        """The preview of the edit: at the end of a kept piece, jump to the next one."""
        if self.previewing < 0 or self.player.state() != QMediaPlayer.PlayingState:
            return
        t = self.player.position() / 1000.0
        if self.previewing >= len(self.cuts):
            self.stop_preview()
            return
        c = self.cuts[self.previewing]
        if t >= c["f"] - 0.03:
            self.previewing += 1
            if self.previewing < len(self.cuts):
                self.player.setPosition(int(self.cuts[self.previewing]["d"] * 1000))
            else:
                self.player.pause()
                self.stop_preview()

    def toggle_preview(self):
        if self.previewing >= 0:
            self.player.pause()
            self.stop_preview()
            return
        if not self.cuts:
            return
        self.previewing = 0
        self.b_preview.setText(_("■ Stop"))
        self.player.setPosition(int(self.cuts[0]["d"] * 1000))
        self.player.play()

    def stop_preview(self):
        if self.previewing >= 0:
            self.previewing = -1
        if self.project:
            self.b_preview.setText(_("▶ Watch the edit") if self.project["type"] == "video" else _("▶ Listen to the edit"))

    # ---- producing the edit ----
    def show_production(self, state):
        self.settings.setVisible(state == "settings")
        self.following.setVisible(state == "following")
        self.finished.setVisible(state == "finished")
        self.fail.setVisible(state == "failed")

    def produce_or_stop(self):
        if self.task is not None:
            self.task["cancelled"] = True
            if self.worker:
                self.worker.cancelled = True
            _kill_proc(self.task.get("proc"))
            return
        if not self.cuts or self.thread or not self.project:
            return
        self.editor.commit_active()
        fmt = self.format.currentData() or "mp4"
        src = Path(self.project["source"])
        out = src.with_name(f"{src.stem}_edit.{fmt}")
        k = 1
        while out.exists() or any(out.with_suffix("." + e).exists() for e in ("txt", "edl")) or glob.glob(glob.escape(str(out.with_suffix(""))) + ".*.srt"):
            k += 1
            out = src.with_name(f"{src.stem}_edit-{k}.{fmt}")
        cuts = [dict(c) for c in self.cuts]
        if fmt == "mp4" and self.project["type"] == "video":
            cuts = on_frames(cuts, (self.project.get("video") or {}).get("fps") or 0.0, self.project.get("duration") or 0.0)
        image_fade = self.between == "fade" and self.mode_value == "keep" and any(c.get("vi") or c.get("vo") for c in self.cuts)
        fade = PASSAGE_FADE if image_fade else SOUND_FADE
        mode = self.mode_value
        project = dict(self.project)
        tokens = list(self.tokens)
        d = Path(project["dir"])
        # what is needed to make the cuts again once the words around them are placed on the sound
        align_lang = self.align_language() if align_runtime() else None
        recut = dict(ranges=self.page.ranges(), inverse=(mode == "cut"), estimated=self.estimated,
                     removed=(self.page.sel == STRUCK).copy() if mode == "keep" and self.page.struck_ranges() else None,
                     passage_fade=PASSAGE_FADE if self.between == "fade" else 0.0)
        frames = (project.get("video") or {}).get("fps") or 0.0 if fmt == "mp4" and project["type"] == "video" else None
        # the subtitles of the edit: the ones drawn into the picture, the files beside it
        burn = self.subs.currentData() if fmt == "mp4" and project["type"] == "video" else "none"
        captions = burn in self.texts and self.caption_style.currentData() == "captions"
        srt_files = self.srt_files.isChecked()
        keys = sorted(self.texts) if srt_files else ([burn] if burn in self.texts and not captions else [])
        burn_tokens = list(self.texts[burn]["tokens"]) if captions else None
        burn_code = (self.src_lang if burn == "src" else burn) if burn in self.texts else None
        sub_line = None
        if burn_code is not None:
            sub_line = _("In the picture: %1", lang_label(burn_code)) + (", " + _("Instagram-like captions") if captions else "")
        texts = {k: list(self.texts[k]["tokens"]) for k in keys}
        codes = {k: (self.src_lang if k == "src" else k) for k in keys}
        tk = toolkit_dir(self.cfg)
        stored = {k: sorted(self.cues[k]["cues"]) for k in keys if k in self.cues}
        square = fmt == "mp4" and project["type"] == "video" and self.frame.currentData() == "square"
        finish = None
        if self.sound.currentData() == "finish" and project.get("audio") is not None:
            where = self.toolkit_for_sound()
            if not where:
                return
            if free_gpu({}, wait=False):
                time.sleep(1.0)
            if not self.memory_ok(int(SOUND_RAM_GB * 1024)):
                return
            finish = {"toolkit": where, "channels": (project.get("audio") or {}).get("channels", 2)}
        style = SUBTITLE_STYLE
        if project.get("video"):
            w, h = project["video"].get("width", 0), project["video"].get("height", 0)
            if square and w > 0 and h > 0:
                w = h = min(w, h)
            style = scale_style(SUBTITLE_STYLE, w, h)
        size = (w, h) if project.get("video") else (0, 0)
        self.task = {"cancelled": False, "progress": 0.0, "message": "", "proc": None, "sound": None}
        task = self.task

        def work(w):
            stop = threading.Event()
            free_gpu(task, wait=False)

            def pump():
                while not stop.is_set():
                    w.progress.emit(task["progress"], _("Exporting… %1 %", int(task["progress"] * 100)) + ("  ·  " + task["message"] if task["message"] else ""))
                    stop.wait(0.4)
            threading.Thread(target=pump, daemon=True).start()
            try:
                if align_lang:
                    try:
                        say = lambda t: task.update(message=t)  # noqa: E731
                        if not align_ready(align_lang):
                            download_align_model(align_lang, task, say)
                        bounds = place_joins(d, d / "audio16k.wav", tokens, cut_joins(tokens, recut["ranges"], recut["inverse"]), align_lang, task, say)
                        placed = compute_cuts(d / "audio16k.wav", tokens, recut["ranges"], SOUND_FADE, project["duration"], bounds=bounds, **{k: v for k, v in recut.items() if k != "ranges"})
                        if frames is not None:
                            placed = on_frames(placed, frames, project.get("duration") or 0.0)
                        if placed:
                            cuts[:] = placed
                            task["aligned"] = len(bounds)
                    except Cancelled:
                        raise
                    except Exception as ex:  # no network, no room: the cuts as they were
                        task["aligned_error"] = str(ex)[:200]
                    task["message"] = ""
                paths = {}
                if texts:
                    task["message"] = _("Making the subtitles…")
                for key, toks in texts.items():
                    cues = cues_in_edit(stored[key], cuts) if key in stored else make_cues(tokens_in_edit(toks, cuts), codes[key], tk, task, d)
                    path = out.with_name(f"{out.stem}.{codes[key] or 'src'}.srt") if srt_files else d / "burn.srt"
                    with open(path, "w", encoding="utf-8") as f:
                        f.write(srt_text(cues))
                    paths[key] = path
                task["message"] = ""
                if finish:
                    finish["path_first"] = ensure_ffmpeg_tools(lambda t: task.update(message=t), task)
                    finish["python"] = prepare_toolkit_python(TOOLKIT_PACKAGES["sound"], lambda t: task.update(message=t), task)
                    task["message"] = ""
                burn_style = style
                if captions:
                    ass = d / "captions.ass"
                    with open(ass, "w", encoding="utf-8") as f:
                        f.write(captions_ass(tokens_in_edit(burn_tokens, cuts), *size))
                    paths[burn], burn_style = ass, None
                if fmt == "mp4":
                    produce_video(task, project["source"], cuts, fade, image_fade, out,
                                  burn=(paths[burn], burn_style) if burn in paths else None,
                                  tracks=[(codes[k], paths[k]) for k in keys if srt_files], square=square, finish=finish,
                                  has_audio=bool(project.get("audio")),
                                  audio_channels=(project.get("audio") or {}).get("channels", 2))
                else:
                    produce_audio(task, project["source"], cuts, project.get("audio"), fmt, out, finish=finish)
            finally:
                stop.set()
            write_logs(out, project, tokens, cuts, mode, fade, image_fade, fmt, square=square, sound=task.get("sound"), subtitles=sub_line,
                       aligned=task.get("aligned", 0) if align_lang else None)
            return out

        def done(path):
            self.task = None
            self.last_out = str(path)
            if align_lang and self.project and Path(self.project["dir"]) == d:
                self.on_selection()     # the preview too follows the words placed on the sound
            size = os.path.getsize(path)
            kept = sum(c["f"] - c["d"] for c in cuts)
            self.fin_detail.setText(f'<span style="color:{C_OK}; font-weight:700">' + _("Edit finished") + "</span> · " + plain(kept) + f" · {size / 1e6:.1f} MB")
            self.fin_path.setText(str(path))
            self.fin_logs.setText(_("Beside it: the log of the cuts (.txt), the edit list (.edl) and the subtitles (.srt).") if srt_files
                                  else _("Beside it: the log of the cuts (.txt) and the edit list (.edl)."))
            summary = sound_summary(task.get("sound"))
            self.fin_sound.setText(_("Sound: %1", "; ".join(summary)) if summary else "")
            self.fin_sound.setVisible(bool(summary))
            self.show_production("finished")
            self.enable(True)

        def failed(msg):
            self.task = None
            if msg:
                self.fail.setText(_("The edit could not be made: %1", msg))
                self.show_production("failed")
                QtCore.QTimer.singleShot(8000, lambda: self.show_production("settings") if self.fail.isVisible() else None)
            else:
                self.show_production("settings")
            self.enable(True)
        self.progress.setValue(0)
        self.f_text.setText(_("Exporting… %1 %", 0))
        self.show_production("following")
        self.b_produce.setEnabled(False)
        self.run_in_background(work, done, failed)

    def closeEvent(self, e):
        if self.task is not None:
            self.task["cancelled"] = True
            _kill_proc(self.task.get("proc"))
        if self.worker:
            self.worker.cancelled = True
            for sig in (self.worker.done, self.worker.failed, self.worker.progress):
                try:
                    sig.disconnect()
                except TypeError:
                    pass
        if self.thread is not None:
            self.thread.quit()
            if not self.thread.wait(5000):
                self._closing_thread = (self.thread, self.worker)
                self.thread.setParent(None)
            self.thread, self.worker = None, None
        self.player.stop()
        super().closeEvent(e)


class FinderFiles(QtCore.QObject):
    """QEvent.FileOpen → the window's drop, gathered a moment so a video and its .srt go together."""

    def __init__(self, window):
        super().__init__(window)
        self.window, self.urls = window, []
        self.timer = QtCore.QTimer(self)
        self.timer.setSingleShot(True)
        self.timer.setInterval(200)
        self.timer.timeout.connect(self.flush)

    def eventFilter(self, obj, e):
        if e.type() == QtCore.QEvent.FileOpen:
            url = e.url() if not e.file() else QtCore.QUrl.fromLocalFile(e.file())
            if url.isValid():
                self.urls.append(url)
                self.timer.start()
            return True
        return False

    def flush(self):
        urls, self.urls = self.urls, []
        if urls:
            self.window.open_dropped(urls)


def self_test_setup(steps):
    """`--self-test-setup[=step,step…]`: the getting-started steps run without a window, each one
    reported on a line, for the builds (CI) and for a Mac where the page fails. Steps: probe,
    ffmpeg, whisper (the tiny model), transcription (a voice from `say`), toolkit, claude-env (anthropic), ffmpeg-tools, ytdlp,
    anthropic (a refused key must be refused, not fail on the certificates), sound (torch, long),
    claude-install. Exit code 1 when one step failed."""
    import traceback
    task = {"cancelled": False, "proc": None}
    say = lambda text: print("   …", text, flush=True)
    failed = []

    def step(name, fn):
        if steps and name not in steps:
            return
        t0 = time.time()
        print(f"== {name}", flush=True)
        try:
            result = fn()
            print(f"OK {name} ({time.time() - t0:.0f} s): {str(result)[:300]}", flush=True)
        except Exception as ex:
            traceback.print_exc()
            print(f"FAILED {name} ({time.time() - t0:.0f} s): {type(ex).__name__}: {ex}", flush=True)
            failed.append(name)

    def check_ffmpeg():
        exe = ffmpeg_exe()
        if not exe:
            raise RuntimeError("no ffmpeg")
        r = subprocess.run([exe, "-hide_banner", "-version"], capture_output=True, text=True, timeout=60, **_RUN_FLAGS)
        if r.returncode != 0:
            raise RuntimeError(r.stderr[-300:])
        return exe + " · " + r.stdout.splitlines()[0]

    def check_export():
        """A synthetic video cut and joined into MP4 and M4A — including when ffprobe is absent
        (the Windows and Level-1 macOS bundles), and with an apostrophe in the subtitle path."""
        global ffprobe_exe
        exe = ffmpeg_exe()
        if not exe:
            raise RuntimeError("no ffmpeg")
        folder = Path(tempfile.mkdtemp(prefix="rve-export-"))
        try:
            sub_dir = folder / "O'Connor"
            sub_dir.mkdir()
            src = sub_dir / "src.mp4"
            srt = sub_dir / "subs.srt"
            subprocess.run([exe, "-nostdin", "-y", "-v", "error",
                            "-f", "lavfi", "-i", "testsrc2=s=320x180:r=25:d=3",
                            "-f", "lavfi", "-i", "sine=f=440:d=3:sample_rate=48000",
                            "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac", str(src)],
                           check=True, timeout=120, **_RUN_FLAGS)
            srt.write_text("1\n00:00:00,000 --> 00:00:01,500\nHello world\n\n", encoding="utf-8")
            real_probe = ffprobe_exe
            try:
                ffprobe_exe = lambda: None
                info = probe(str(src))
                if info.get("type") != "video" or not (info.get("video") or {}).get("width"):
                    raise RuntimeError(f"probe without ffprobe failed: {info!r}")
                cuts = on_frames([{"d": 0.2, "f": 1.2, "fi": 0.03, "fo": 0.03, "vi": False, "vo": False, "range": [0, 1]},
                                  {"d": 1.8, "f": 2.8, "fi": 0.03, "fo": 0.03, "vi": False, "vo": False, "range": [2, 3]}],
                                 info["video"]["fps"], info["duration"])
                out_mp4 = sub_dir / "out.mp4"
                produce_video({"cancelled": False, "progress": 0.0, "message": "", "proc": None},
                              str(src), cuts, SOUND_FADE, False, out_mp4, burn=(srt, SUBTITLE_STYLE))
                if not out_mp4.is_file() or out_mp4.stat().st_size < 1024:
                    raise RuntimeError("MP4 export empty")
                out_m4a = sub_dir / "out.m4a"
                produce_audio({"cancelled": False, "progress": 0.0, "message": "", "proc": None},
                              str(src), cuts, info["audio"], "m4a", out_m4a)
                if not out_m4a.is_file() or out_m4a.stat().st_size < 512:
                    raise RuntimeError("M4A export empty")
                return f"mp4={out_mp4.stat().st_size}B m4a={out_m4a.stat().st_size}B"
            finally:
                ffprobe_exe = real_probe
        finally:
            shutil.rmtree(folder, ignore_errors=True)

    def whisper():
        if not whisper_available():
            raise RuntimeError("faster-whisper missing")
        if not download_whisper_model("tiny"):
            raise RuntimeError("the model is not where it should be")
        return MODELS_DIR

    def transcription():
        """A voice spoken by `say` (macOS), heard by the tiny model: the words must come back."""
        import tempfile
        if sys.platform != "darwin":
            return "skipped (macOS only)"
        folder = tempfile.mkdtemp(prefix="rve-words-")
        voice, wav = os.path.join(folder, "voice.aiff"), os.path.join(folder, "voice.wav")
        subprocess.run(["say", "-o", voice, "The quick brown fox jumps over the lazy dog."], check=True, timeout=120)
        info = probe(voice)
        extract_audio(voice, wav)
        words, language, _heard = transcribe(wav, None, "tiny", info.get("duration") or 5, lambda f: None, lambda: False)
        text = " ".join(w[0] for w in words)
        if "fox" not in text.lower():
            raise RuntimeError(f"heard: {text!r}")
        return f"{language}: {text}"

    def toolkit():
        d = install_toolkit(say, task)
        if not toolkit_dir():
            raise RuntimeError("not found after the install")
        probe_setup(load_config())  # the getting started's check, with the toolkit there and its Python not yet
        return d

    def ffmpeg_tools():
        own = ensure_ffmpeg_tools(say, task)
        for name in ("ffmpeg", "ffprobe"):
            exe = os.path.join(own, name) if own else shutil.which(name)
            r = subprocess.run([exe, "-hide_banner", "-version"], capture_output=True, text=True, timeout=60)
            if r.returncode != 0:
                raise RuntimeError(f"{exe}: {r.stderr[-300:]}")
        # the toolkit's resampling, as finaliser.py and nettoyer.py ask for it
        exe = os.path.join(own, "ffmpeg") if own else shutil.which("ffmpeg")
        r = subprocess.run([exe, "-v", "error", "-f", "lavfi", "-i", "sine=f=440:d=1:sample_rate=44100", "-af",
                            "aresample=resampler=soxr:precision=28:out_sample_rate=48000", "-f", "null", "-"],
                           capture_output=True, text=True, timeout=60)
        if r.returncode != 0:
            raise RuntimeError(f"soxr: {r.stderr[-300:]}")
        return own or "the system's"

    def ytdlp():
        exe = fetch_ytdlp(lambda f: None, lambda: False)
        r = subprocess.run([exe, "--version"], capture_output=True, text=True, timeout=120)
        if r.returncode != 0:
            raise RuntimeError(r.stderr[-300:])
        return exe + " " + r.stdout.strip()

    def anthropic():
        ok, msg = anthropic_key_test("sk-ant-self-test-not-a-key")
        if ok or msg != _("The key is refused by Anthropic."):
            raise RuntimeError(msg)
        return msg

    def sound():
        """The libraries, then finaliser.py on a voice with hum and noise (macOS: spoken by `say`)."""
        import tempfile
        tk = toolkit_dir() or install_toolkit(say, task)
        own = ensure_ffmpeg_tools(say, task)
        py = prepare_toolkit_python(TOOLKIT_PACKAGES["sound"], say, task)
        folder = tempfile.mkdtemp(prefix="rve-sound-")
        voice, src = os.path.join(folder, "voice.aiff"), os.path.join(folder, "test.wav")
        text = "This is a short test of the improved sound. " * 3
        if sys.platform == "darwin":
            subprocess.run(["say", "-o", voice, text], check=True, timeout=120)
        else:
            subprocess.run([ffmpeg_exe(), "-v", "error", "-f", "lavfi", "-i", "sine=f=220:d=8", voice + ".wav"], check=True)
            voice += ".wav"
        subprocess.run([ffmpeg_exe(), "-v", "error", "-y", "-i", voice, "-f", "lavfi", "-i", "anoisesrc=a=0.02:d=12",
                        "-f", "lavfi", "-i", "sine=f=50:d=12", "-filter_complex",
                        "[0]aresample=48000[v];[1]aresample=48000[n];[2]aresample=48000,volume=0.05[h];[v][n][h]amix=inputs=3:duration=first",
                        "-ar", "48000", "-ac", "1", src], check=True, timeout=120)
        done, report = finish_sound(task, tk, src, "wav", 1, folder, python=py, path_first=own)
        return f"{done} · " + "; ".join(sound_summary(report))

    def claude_install():
        exe = find_claude() or install_claude(say, task)
        r = subprocess.run([exe, "--version"], capture_output=True, text=True, timeout=120, env=claude_child_env())
        return exe + " " + r.stdout.strip()

    print("self test", APP, VERSION, sys.platform, platform.machine(), "frozen" if getattr(sys, "frozen", False) else "source",
          "data:", DATA_DIR, flush=True)
    step("probe", lambda: probe_setup(load_config()))
    step("ffmpeg", check_ffmpeg)
    step("export", check_export)
    step("whisper", whisper)
    step("transcription", transcription)
    step("toolkit", toolkit)
    step("claude-env", lambda: prepare_toolkit_python(TOOLKIT_PACKAGES["claude"], say, task))
    step("ffmpeg-tools", ffmpeg_tools)
    step("ytdlp", ytdlp)
    step("anthropic", anthropic)
    if steps:     # long, or touching the person's home: only when asked by name
        step("sound", sound)
        step("claude-install", claude_install)
    print("self test:", "FAILED " + ", ".join(failed) if failed else "all passed", flush=True)
    return 1 if failed else 0


def main():
    # The Windows and macOS builds: a child that multiprocessing starts (its resource tracker,
    # which faster-whisper's libraries bring up) runs this same program; without this it would
    # start a second app, and the first one would wait for it when it quits.
    import multiprocessing
    multiprocessing.freeze_support()
    for a in sys.argv[1:]:
        if a.startswith("--self-test-setup"):
            steps = [s for s in a.partition("=")[2].split(",") if s]
            sys.exit(self_test_setup(steps))
    try:
        locale.setlocale(locale.LC_TIME, "")
    except locale.Error:
        pass
    if hasattr(QtCore.Qt, "HighDpiScaleFactorRoundingPolicy"):
        QtGui.QGuiApplication.setHighDpiScaleFactorRoundingPolicy(QtCore.Qt.HighDpiScaleFactorRoundingPolicy.PassThrough)
    QtWidgets.QApplication.setAttribute(QtCore.Qt.AA_EnableHighDpiScaling, True)
    QtWidgets.QApplication.setAttribute(QtCore.Qt.AA_UseHighDpiPixmaps, True)
    app = QtWidgets.QApplication(sys.argv)
    load_bundled_fonts()
    app.setApplicationName("reader's video editor")
    app.setDesktopFileName(APP)
    app.setWindowIcon(_icon())
    qt_tr = QtCore.QTranslator(app)
    qt_dir = QtCore.QLibraryInfo.location(QtCore.QLibraryInfo.TranslationsPath)
    if any(qt_tr.load("qtbase_" + name, qt_dir) for name in (_LANG, {"pt": "pt_BR"}.get(_LANG, _LANG))):
        app.installTranslator(qt_tr)
    args = [a for a in sys.argv[1:] if not a.startswith("-")]
    source = next((a for a in args if is_url(a) or Path(a).suffix.lower() in EXT_VIDEO | EXT_AUDIO or a.endswith(PROJECT_EXT)), None)
    srt = next((a for a in args if a != source and a.lower().endswith(".srt")), None)
    w = Main(source, srt)
    w.show()
    # macOS hands the files opened from the Finder (double click, Open With, the Dock icon) as
    # events, not as arguments: the first one may come before the window, then later ones
    finder = FinderFiles(w)
    app.installEventFilter(finder)
    QtCore.QTimer.singleShot(0, finder.flush)
    sys.exit(app.exec_())


if __name__ == "__main__":
    main()
