"""MongoDB query policy: what a model-written aggregation pipeline may do.

The model returns JSON {"collection": ..., "pipeline": [...]}. We parse it, validate the PARSED structure,
and execute that structure (never the model's text). Rules:
  * only read-only stages (no $out/$merge, no admin or search stages),
  * only allow-listed operators (no server-side JavaScript: $function, $accumulator, $where),
  * every collection touched ($lookup, $unionWith, the base collection) must be in the caller's allowed set,
  * limits on size, depth, stages, lookups, regex length, $limit/$skip/$sample,
  * the final result is capped. Extended-JSON values that could carry code (Code, DBRef, Binary) are rejected.
Operators are checked as keys only: "$field" strings are field paths, "$$var" strings are checked separately.
"""

from __future__ import annotations

import math
import re
from dataclasses import dataclass, field
from datetime import datetime

from bson import json_util
from bson.decimal128 import Decimal128
from bson.int64 import Int64
from bson.objectid import ObjectId
from bson.regex import Regex

from pipeline.sqlpolicy import UnsafeQuery, clean_sql

STAGES = frozenset("""$match $project $group $sort $limit $skip $count $unwind $addFields $set $unset $lookup $unionWith
$sample $bucket $bucketAuto $sortByCount $replaceRoot $replaceWith $setWindowFields""".split())

# Pure-computation expression, accumulator, query and window operators.
OPERATORS = frozenset("""$abs $add $ceil $divide $exp $floor $ln $log $log10 $mod $multiply $pow $round $sqrt $subtract $trunc
$arrayElemAt $arrayToObject $concatArrays $filter $first $in $indexOfArray $isArray $last $map $objectToArray $range $reduce
$reverseArray $size $slice $sortArray $zip $firstN $lastN $maxN $minN $and $not $or $nor $cmp $eq $gt $gte $lt $lte $ne $nin
$cond $ifNull $switch $dateAdd $dateDiff $dateFromParts $dateFromString $dateSubtract $dateToParts $dateToString $dateTrunc
$dayOfMonth $dayOfWeek $dayOfYear $hour $isoDayOfWeek $isoWeek $isoWeekYear $millisecond $minute $month $second $toDate $week
$year $mergeObjects $getField $setField $allElementsTrue $anyElementTrue $setDifference $setEquals $setIntersection
$setIsSubset $setUnion $concat $indexOfBytes $indexOfCP $ltrim $regexFind $regexFindAll $regexMatch $replaceOne $replaceAll
$rtrim $split $strLenBytes $strLenCP $strcasecmp $substr $substrBytes $substrCP $toLower $toUpper $trim $convert $isNumber
$toBool $toDecimal $toDouble $toInt $toLong $toObjectId $toString $type $sum $avg $min $max $push $addToSet $stdDevPop
$stdDevSamp $count $median $percentile $top $bottom $topN $bottomN $exists $expr $regex $options $mod $all $elemMatch
$literal $let $rank $denseRank $documentNumber $shift $derivative $integral $expMovingAvg $covariancePop $covarianceSamp
$linearFill $locf $cumulativeSum""".split())
# Stage-argument keys that are operators by position (not in OPERATORS but valid inside specific stages).
STAGE_KEYS = frozenset("""$lookup $unionWith $unwind $bucket $bucketAuto $sortByCount $replaceRoot $replaceWith $setWindowFields
$project $group $match $sort $limit $skip $count $sample $addFields $set $unset""".split())
SAFE_TYPES = frozenset({str, int, float, bool, type(None), datetime, ObjectId, Int64, Decimal128, Regex})
SAFE_VARIABLES = frozenset({"ROOT", "CURRENT", "NOW", "REMOVE"})
_NAME = re.compile(r"[A-Za-z0-9_][A-Za-z0-9_.-]{0,100}")
_USER_VAR = re.compile(r"[a-z][A-Za-z0-9_]*")


@dataclass(frozen=True)
class MongoPolicy:
    max_chars: int = 4000
    max_stages: int = 24            # counted across nested pipelines
    max_depth: int = 16
    max_lookups: int = 3
    max_regex: int = 100
    max_string: int = 500
    max_array: int = 200
    max_skip: int = 100_000
    max_sample: int = 1000


DEFAULT_POLICY = MongoPolicy()


@dataclass
class MongoQuery:
    collection: str
    pipeline: list = field(default_factory=list)

    def render(self) -> str:
        return json_util.dumps({"collection": self.collection, "pipeline": self.pipeline})


def _ident(text) -> str:
    return re.sub(r"[^\w.$ -]", "", str(text))[:40]


def clean_mql(raw: str) -> str:
    """Strip fences and surrounding chatter: keep the outermost {...}."""
    text = clean_sql(raw)
    a, b = text.find("{"), text.rfind("}")
    return text[a:b + 1] if a != -1 and b > a else text


class _State:
    def __init__(self, policy: MongoPolicy, allowed: set[str]):
        self.policy, self.allowed, self.stages, self.lookups = policy, allowed, 0, 0


def _collection(name, st: _State) -> str:
    if not isinstance(name, str) or not _NAME.fullmatch(name) or name.startswith("system."):
        raise UnsafeQuery("Invalid collection name.")
    if name not in st.allowed:
        raise UnsafeQuery(f"Unknown collection(s): {_ident(name)}.")
    return name


def _int(value, lo: int, hi: int, what: str) -> int:
    if isinstance(value, bool) or not isinstance(value, (int, Int64)) or not lo <= int(value) <= hi:
        raise UnsafeQuery(f"{what} must be an integer between {lo} and {hi}.")
    return int(value)


def _check_regex(pattern, st: _State) -> None:
    pattern = pattern.pattern if isinstance(pattern, Regex) else pattern
    if isinstance(pattern, str) and len(pattern) > st.policy.max_regex:
        raise UnsafeQuery("Regular expression is too long.")


def _walk(node, depth: int, st: _State) -> None:
    if depth > st.policy.max_depth:
        raise UnsafeQuery("The query is nested too deeply.")
    if isinstance(node, dict):
        for key, value in node.items():
            if not isinstance(key, str) or "\0" in key:
                raise UnsafeQuery("Invalid field name.")
            if key.startswith("$"):
                if key not in OPERATORS and key not in STAGE_KEYS:
                    raise UnsafeQuery(f"Operator '{_ident(key)}' is not allowed.")
                if key in ("$regex",):
                    _check_regex(value, st)
                if key in ("$regexMatch", "$regexFind", "$regexFindAll") and isinstance(value, dict):
                    _check_regex(value.get("regex"), st)
            _walk(value, depth + 1, st)
    elif isinstance(node, list):
        if len(node) > st.policy.max_array:
            raise UnsafeQuery("An array in the query is too long.")
        for item in node:
            _walk(item, depth + 1, st)
    else:
        kind = type(node)                      # exact types: bson.Code is a str subclass and must not pass as a plain string
        if kind is str:
            if len(node) > st.policy.max_string or "\0" in node:
                raise UnsafeQuery("A string in the query is too long.")
            if node.startswith("$$"):
                name = node[2:].split(".")[0]
                if name not in SAFE_VARIABLES and not _USER_VAR.fullmatch(name):
                    raise UnsafeQuery(f"Variable '$${_ident(name)}' is not allowed.")
        elif kind is float:
            if not math.isfinite(node):
                raise UnsafeQuery("Non-finite numbers are not allowed.")
        elif kind is Regex:
            _check_regex(node, st)
        elif kind not in SAFE_TYPES:
            raise UnsafeQuery(f"Values of type {kind.__name__} are not allowed.")


def _check_pipeline(pipeline, depth: int, st: _State) -> None:
    if not isinstance(pipeline, list):
        raise UnsafeQuery("pipeline must be a list of stages.")
    for stage in pipeline:
        st.stages += 1
        if st.stages > st.policy.max_stages:
            raise UnsafeQuery("The pipeline has too many stages.")
        if not isinstance(stage, dict) or len(stage) != 1:
            raise UnsafeQuery("Each stage must be an object with exactly one stage name.")
        (name, arg), = stage.items()
        if name not in STAGES:
            raise UnsafeQuery(f"Stage '{_ident(name)}' is not allowed.")
        if name == "$lookup":
            st.lookups += 1
            if not isinstance(arg, dict) or not set(arg) <= {"from", "localField", "foreignField", "as", "let", "pipeline"}:
                raise UnsafeQuery("Invalid $lookup.")
            if st.lookups > st.policy.max_lookups:
                raise UnsafeQuery("The query has too many lookups.")
            _collection(arg.get("from"), st)
            if "pipeline" in arg:
                _check_pipeline(arg["pipeline"], depth + 1, st)
            _walk({k: v for k, v in arg.items() if k not in ("from", "pipeline")}, depth + 1, st)
        elif name == "$unionWith":
            if isinstance(arg, str):
                _collection(arg, st)
            elif isinstance(arg, dict) and set(arg) <= {"coll", "pipeline"}:
                _collection(arg.get("coll"), st)
                _check_pipeline(arg.get("pipeline", []), depth + 1, st)
            else:
                raise UnsafeQuery("Invalid $unionWith.")
        elif name == "$limit":
            _int(arg, 1, 10**9, "$limit")
        elif name == "$skip":
            _int(arg, 0, st.policy.max_skip, "$skip")
        elif name == "$sample":
            if not isinstance(arg, dict) or set(arg) != {"size"}:
                raise UnsafeQuery("Invalid $sample.")
            _int(arg["size"], 1, st.policy.max_sample, "$sample size")
        else:
            _walk(arg, depth + 1, st)


def validate_query(text: str, allowed_collections: set[str], policy: MongoPolicy = DEFAULT_POLICY) -> MongoQuery:
    """Return the parsed query if it may run, else raise UnsafeQuery."""
    if len(text) > policy.max_chars:
        raise UnsafeQuery("The query is too long.")
    try:
        data = json_util.loads(text)
    except (ValueError, RecursionError, TypeError):
        raise UnsafeQuery("The query is not valid JSON.")
    if not isinstance(data, dict) or set(data) != {"collection", "pipeline"}:
        raise UnsafeQuery('The query must be {"collection": ..., "pipeline": [...]} and nothing else.')
    st = _State(policy, allowed_collections)
    collection = _collection(data["collection"], st)
    _check_pipeline(data["pipeline"], 1, st)
    return MongoQuery(collection, data["pipeline"])


def finalize(query: MongoQuery, max_rows: int) -> MongoQuery:
    """Cap the result: the last stage is a $limit of at most max_rows + 1 (the extra row reveals truncation)."""
    pipeline = list(query.pipeline)
    if pipeline and "$limit" in pipeline[-1]:
        last = int(pipeline[-1]["$limit"])
        pipeline[-1] = {"$limit": last if last <= max_rows else max_rows + 1}
    else:
        pipeline.append({"$limit": max_rows + 1})
    return MongoQuery(query.collection, pipeline)
