"""Authorized D12P source reader with optional verified date display."""
from .shared.render import block,count_tokens,coverage,render,restore
from .shared.vocabulary import configure_tokenizer
from .reader import open_reader,render_baseline

__all__=("block","count_tokens","coverage","render","restore","configure_tokenizer","open_reader","render_baseline")
__version__="4.0.0"
