import json
import re
import numpy as np

import flask
from flask import request, jsonify, Blueprint, current_app, g
from utils import better_json_encoder

from database import get_db

api = Blueprint('api', __name__)

# Disease and drug IDs in the data use only letters, digits, '.', '_' and '-'.
# The longest disease ID (several grouped IDs joined by '_') is 523 characters;
# drug IDs look like DB01438. Anything else is rejected before it reaches
# Neo4j, and accepted values are still passed only as query parameters.
_ID_PATTERN = re.compile(r'[A-Za-z0-9._-]+')
_MAX_LEN = {'disease': 600, 'drug': 64}


class InvalidParameter(ValueError):
    pass


def _id_arg(name, kind):
    value = request.args.get(name, None, type=str)
    if not value:
        raise InvalidParameter('missing parameter: {}'.format(name))
    if len(value) > _MAX_LEN[kind] or not _ID_PATTERN.fullmatch(value):
        raise InvalidParameter('invalid parameter: {}'.format(name))
    return value


@api.errorhandler(InvalidParameter)
def _bad_request(e):
    return jsonify({'error': str(e)}), 400

# Not required as Flask 3 removed the old JSON encoder API.
# api.json_encoder = better_json_encoder(flask.json.JSONEncoder)

######################
# API Starts here
######################


@api.route('/test', methods=['GET'])
def test():
    return 'api test'


@api.route('/diseases', methods=['GET'])
def get_diseases():
    '''
    :return: diseaseID[]
    '''
    db = get_db()
    return jsonify(db.query_diseases())


@api.route('/attention', methods=['GET'])
def get_attention():
    '''
    :return: {'key': attentionTree}
    E.g.: [base_url]/api/attention?disease=0&drug=0
    '''
    disease_id = _id_arg('disease', 'disease')
    drug_id = _id_arg('drug', 'drug')

    db = get_db()
    attention = {}
    # Original Code
    # attention['disease'] = db.query_attention(disease_id, 'disease')
    # attention['drug'] = db.query_attention(drug_id, 'drug')
    # Original Code Ends

    # Modification Code
    _, attention['disease'] = db.query_attention(disease_id, 'disease')
    _, attention['drug'] = db.query_attention(drug_id, 'drug')
    # Modification Code Ends

    return jsonify(attention)


@api.route('/attention_pair', methods=['GET'])
def get_attention_pair():
    '''
    :return: {'attention': {key: attentionTree}, 'paths': path[]}
    E.g.: [base_url]/api/attention_pair?disease=0&drug=0
    '''
    disease_id = _id_arg('disease', 'disease')
    drug_id = _id_arg('drug', 'drug')

    db = get_db()
    res = db.query_attention_pair(disease_id, drug_id)

    return jsonify(res)


@api.route('/drug_predictions', methods=['GET'])
def get_drug_predictions():
    '''
    get drug predictions
    E.g.: [base_url]/api/drug_predictions?disease_id=1687.0&top_n=30

    :return: {
        predictions:{score:number, id: string }[],
        metapath_summary: {node_types: string[], count: number}[]
        }
    '''
    disease_id = _id_arg('disease_id', 'disease')
    db = get_db()
    # Fixed on the server; the request can't ask for more.
    QUERY_N = 200
    predictions = db.query_predicted_drugs(
        disease_id=disease_id, query_n = QUERY_N)
    if predictions is None:
        return jsonify({'error': 'unknown disease'}), 404


    return jsonify(predictions)
