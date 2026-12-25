"""Multinomial naive Bayes for spam (benchmark reference)."""

from spamnb.model import Model, load, save, tokenize, train

__all__ = ["Model", "load", "save", "tokenize", "train"]
