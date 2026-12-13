"""Hosted entry point. Never store learner data on a function's local disk."""
import os
from flask import Flask, jsonify


def hosted_app():
    url = os.environ.get('FRONTIER_DATABASE_URL', '')
    if not url.startswith(('postgresql://','postgres://')):
        url = ''
    if url and os.getenv('FRONTIER_ORIGIN', '').startswith('https://'):
        from app import create_app
        return create_app(database=url, secure=True)

    setup = Flask(__name__, static_folder=None)

    @setup.get('/')
    def home():
        return 'Frontier Studio · Private workspace setup pending.'

    @setup.errorhandler(404)
    @setup.errorhandler(405)
    def unavailable(_):
        return jsonify(error='Private workspace setup pending.'), 503

    return setup


app = hosted_app()
