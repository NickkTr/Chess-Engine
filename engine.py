import chess
import chess.polyglot
import numpy as np
import time
import json
import os
import sys

from utils import softmax
from enum import Enum
from dataclasses import dataclass


class StateValueFlag(Enum):
    EXACT = 0
    LOWERBOUND = 1
    UPPERBOUND = 2


class SearchTimeout(Exception):
    pass


@dataclass
class SearchLimiter:
    deadline: float     # time of deadline until the search ends
    nodes: int = 0

    def check(self) -> None:
        self.nodes += 1
        # Bitmask check every 256 nodes avoids calling perf_counter() too often
        if self.nodes % 256 == 0 and time.perf_counter() >= self.deadline:
            raise SearchTimeout()



PIECE_VALUES = {
    chess.PAWN: 1,
    chess.KNIGHT: 3.2,
    chess.BISHOP: 3.3,
    chess.ROOK: 5,
    chess.QUEEN: 9,
    chess.KING: 10,
}


MOBILITY_SCORES = {
    chess.KNIGHT: 0.03,
    chess.BISHOP: 0.03,
    chess.ROOK: 0.02,
    chess.QUEEN: 0.01
}

MATE_SCORE = 1e5

BOOK_PATH = "openings/baron30.bin"

DEFAULT_SETTINGS = {
    'non_deterministic_moves': False,
    'temperature_beta': 2.0,
    'score_margin': 0.25,
    'verbose': True
}


BASE_DIR = (
    os.path.dirname(sys.executable)
    if getattr(sys, "frozen", False)
    else os.path.dirname(os.path.abspath(__file__))
)

CONFIG_PATH = os.path.join(BASE_DIR, "settings.json")


def load_engine_settings():
    if os.path.exists(CONFIG_PATH):
        with open(CONFIG_PATH, 'r') as fp:
            settings = json.load(fp)
    else:
        settings = {}
        print("info string Settings file not found, using defaults instead")

    # set default values if they aren't present in the array
    for key, value in DEFAULT_SETTINGS.items():
        settings.setdefault(key, value)

    return settings



def get_book_move(board: chess.Board, book_path: str = BOOK_PATH) -> chess.Move | None:
    try:
        with chess.polyglot.open_reader(book_path) as reader:
            # picks a move probabilistically based on its book weight (frequency/winrate)
            entry = reader.weighted_choice(board)
            return entry.move
    except (IndexError, FileNotFoundError):
        # IndexError means the current position is not in the book (out of theory)
        return None



def _side_activity_and_hanging_score(board: chess.Board, side: chess.Color) -> int:
    enemy = not side
    enemy_pawn_attacks = chess.SquareSet()
    for p_sq in board.pieces(chess.PAWN, enemy):
        enemy_pawn_attacks |= board.attacks(p_sq)

    total_score = 0

    # attacked squares not controlled by enemy pawns
    for piece_type, weight in MOBILITY_SCORES.items():
        for sq in board.pieces(piece_type, side):
            controlled = board.attacks(sq) & ~enemy_pawn_attacks
            total_score += len(controlled) * weight


    # hanging pieces check (attacked by enemy, no pieces defending)
    hanging_pieces_value_factor = 0.2
    for piece_type in (chess.PAWN, chess.KNIGHT, chess.BISHOP, chess.ROOK, chess.QUEEN):
        piece_val = PIECE_VALUES[piece_type]
 
        for sq in board.pieces(piece_type, side):
            if board.is_attacked_by(enemy, sq) and not board.is_attacked_by(side, sq):
                total_score -= piece_val * hanging_pieces_value_factor

    return total_score


def evaluate_board_position(board: chess.Board, curr_search_depth: int = 0):
    """
    Evaluate a chess position from the perspective of positive_side.
    Returns a large positive or negative score for checkmate.
    Checkmate scores favor faster wins and therefore include curr_search_depth.
    Stalemate and insufficient-material positions return a neutral score.
    Otherwise, the score is based on the material difference on the board.
    Each side's piece counts are weighted by the values in PIECE_VALUES.
    A positive result favors positive_side, and a negative result favors it less.
    Kings have a value of zero because the game result is handled separately.
    This function does not consider positional or mobility factors.
    """
    if board.is_checkmate():
        white_won = (board.turn != chess.WHITE)

        # if two paths both give mate, without curr_search_depth minimax would rank them equally.
        # by giving a slightly lower score to checkmates that take more moves, we make sure that the bot will
        # always look for the mate as soon as possible
        return MATE_SCORE+curr_search_depth if white_won else -(MATE_SCORE + curr_search_depth)

    if board.is_stalemate() or board.is_insufficient_material():
        return 0


    # material count with bitboards
    score = 0
    for piece_type, value in PIECE_VALUES.items():
        own_count = len(board.pieces(piece_type, chess.WHITE))
        opp_count = len(board.pieces(piece_type, chess.BLACK))
        score += (own_count - opp_count) * value

    score += _side_activity_and_hanging_score(board, chess.WHITE)
    score -= _side_activity_and_hanging_score(board, chess.BLACK)

    return score


# most valuable victim, least valuable attacker based sorting of the moves
def mvv_lva_score(board: chess.Board, move: chess.Move, tt_best_move: chess.Move = None):
    # always favor the best move from the transposition table
    if move == tt_best_move:
        return 1e5

    move_score = 0

    if board.is_capture(move):
        attacker_type = board.piece_at(move.from_square).piece_type
        victim_type = board.piece_at(move.to_square).piece_type if not board.is_en_passant(move) else chess.PAWN

        move_score += 10 * PIECE_VALUES[victim_type] - PIECE_VALUES[attacker_type]

    if move.promotion is not None:
        move_score += PIECE_VALUES[move.promotion]

    return move_score


def find_best_move_time_limited(
    board: chess.Board,
    max_depth: int, 
    time_limit_sec: float,
    transposition_table: dict|None = None,
    settings: dict = DEFAULT_SETTINGS,
) -> chess.Move|None:
    """
    Finds the best move that can possibly be computed in 'time_limit_sec' seconds. Uses iterative deepening. 
    """
    # avoid running the whole loop if find_best_move already works fine
    book_move = get_book_move(board)
    if book_move is not None:
        if settings['verbose']:
            print("info string Responded with book move", flush=True)   
        return book_move

    if transposition_table is None:
        transposition_table = {}

    best_move = None
    
    start_time = time.perf_counter()
    limiter = SearchLimiter(deadline=start_time + time_limit_sec - 0.05) # 0.05 is for the timeout to actually be processed and for the python overhead

    for depth in range(1, max_depth+1):
        try:
            active_limiter = limiter if depth != 1 else None
            best_move = find_best_move(board, depth, transposition_table, settings, active_limiter)
        except SearchTimeout:
            if settings['verbose']:
                print(f"info string time is over, depth reached: {depth - 1}", flush=True)
            
            break


    return best_move



def find_best_move(
    board: chess.Board, 
    depth: int,
    transposition_table: dict|None = None,
    settings: dict = DEFAULT_SETTINGS,
    limiter: SearchLimiter|None = None,
) -> chess.Move|None:
    book_move = get_book_move(board)
    if book_move is not None:
        if settings['verbose']:
            print("info string Responded with book move", flush=True)   
        return book_move

    if transposition_table is None:
        transposition_table = {}

    # heuristic cleanup, TODO: only clear certain entries perhaps, maybe based on their age (oldest ones are removed, or elements from >= k moves ago are removed)?
    if len(transposition_table) > 250e3:
        transposition_table.clear()

    # if we always want to pick the best move, we need to remove the relaxation on alpha beta pruning
    score_margin = settings['score_margin'] if settings['non_deterministic_moves'] else 0
    best_move = None
    best_score = -float('inf')

    # check for the zobrist key, if a best move was found (even if with a lower depth), it's gonna be checked first before the others
    tt_best_move = None
    zobrist_key = chess.polyglot.zobrist_hash(board)
    tt_entry = transposition_table.get(zobrist_key)
    if tt_entry is not None:
        tt_score, tt_depth, flag, tt_best_move = tt_entry

        # if the depth is >= the one we are asking to evaluate at, we already found the best move for this position previously,
        # no need to recompute it
        if tt_depth >= depth:
            best_score  = tt_entry
            return tt_best_move

    # computer_side = board.turn
    legal_moves = sorted(board.legal_moves, key=lambda move: mvv_lva_score(board, move, tt_best_move), reverse=True)


    moves = list(legal_moves)
    move_scores = np.full((len(moves),), -np.inf, dtype=np.float32)

    # this is pre-checked here because as soon as board.push(move) is ran the turn switches
    is_white = board.turn == chess.WHITE

    for idx, move in enumerate(legal_moves):
        board.push(move)
        try:
            if is_white:
                eval_score = minimax(board, depth-1, transposition_table, alpha = best_score - score_margin, limiter=limiter)
            else:
                eval_score = -minimax(board, depth-1, transposition_table, beta = -best_score + score_margin, limiter=limiter)
        finally:
            board.pop()


        move_scores[idx] = eval_score

        if eval_score > best_score:
            best_score = eval_score
            best_move = move


    # add or update the move and its score in the transposition table
    if tt_entry is None or depth >= tt_entry[1]:
        transposition_table[zobrist_key] = (best_score, depth, StateValueFlag.EXACT, best_move)


    # skip the move selections step if the settings always require the best move 
    if not settings['non_deterministic_moves']:
        return best_move

    return select_move_softmax(moves, move_scores, best_score, score_margin, settings)


def select_move_softmax(
    moves: list[chess.Move], 
    move_scores: np.ndarray, 
    best_score: float, 
    score_margin: float, 
    settings: dict
):
    """ Randomly selects a move between the best ones in 'moves' using softmax to give higher probability to moves with higher scores  """
    # last indices correspond to the top moves
    threshold = best_score - score_margin if np.isfinite(best_score) else -np.inf
    kept_mask = move_scores >= threshold

    kept_moves = [move for move, keep in zip(moves, kept_mask) if keep]
    kept_scores = move_scores[kept_mask]

    probs = softmax(kept_scores, beta=settings['temperature_beta'])
    selected_idx = int(np.random.choice(len(kept_moves), p=probs))
    selected_move = kept_moves[selected_idx]

    if settings['verbose']:
        print(
            f"info string kept: {len(kept_moves)}\n"
            f"info string scores: {np.round(kept_scores, 2)}\n"
            f"info string probs: {np.round(probs, 2)}\n"
            f"info string picked best move: {kept_scores[selected_idx] == best_score}\n",
            flush=True,
        )

    return selected_move


# TODO: refactor this function, it's too long
def minimax(
    board: chess.Board, 
    depth: int, 
    transposition_table: dict|None = None,
    alpha: float = -float('inf'),
    beta: float = float('inf'),
    limiter: SearchLimiter|None = None
) -> float:  

    if board.is_repetition(2):
        return 0

    if limiter is not None:
        limiter.check()

    if transposition_table is None:
        transposition_table = {}

    alpha_original = alpha
    beta_original = beta
    
    zobrist_key = chess.polyglot.zobrist_hash(board)

    # check the transposition table
    tt_best_move = None
    tt_entry = transposition_table.get(zobrist_key)
    if tt_entry is not None:
        cached_score, cached_depth, flag, tt_best_move = tt_entry

        # the cached score is only valid if it's obtained from a depth >= equal to the one at which we're trying to evaluate
        if cached_depth >= depth:
            if flag == StateValueFlag.EXACT:
                return cached_score

            elif flag == StateValueFlag.LOWERBOUND:
                alpha = max(alpha, cached_score)

            else: # flag is upper bound
                beta = min(beta, cached_score)

            
            if alpha >= beta:
                return cached_score

    
    if depth == 0 or board.is_game_over():
        # we always reurn the heuristic evaluation from the computer's POV.
        return evaluate_board_position(board, curr_search_depth=depth)

    best_val = None
    best_move = None

    # white's turn: we try to maximize the score
    if board.turn == chess.WHITE:
        maxEval = -float('inf')
        legal_moves = board.legal_moves if depth == 1 else sorted(board.legal_moves, key=lambda move: mvv_lva_score(board, move, tt_best_move), reverse=True)

        for move in legal_moves:
            board.push(move)
            try:
                eval = minimax(board, depth-1, transposition_table, alpha, beta, limiter)
            finally:
                board.pop()
            
            # board.pop()

            if eval > maxEval:
                best_move = move
                maxEval = eval

            alpha = max(alpha, eval)
            if beta <= alpha:
                break

        best_val = maxEval


    # black's turn, we try to minimize the score
    else:
        minEval = float('inf')
        legal_moves = board.legal_moves if depth == 1 else sorted(board.legal_moves, key=lambda move: mvv_lva_score(board, move, tt_best_move), reverse=True)

        for move in legal_moves:
            board.push(move)
            try:
                eval = minimax(board, depth-1, transposition_table, alpha, beta, limiter)
            finally:
                board.pop()
            # board.pop()
            
            if eval < minEval:
                best_move = move
                minEval = eval

            beta = min(beta, eval)
            if beta <= alpha:
                break

        best_val = minEval


    # if the transposition table doesn't have the current position or the current position is evaluated
    # at a higher depth we insert/overwrite the entry in the table
    if tt_entry is None or depth >= tt_entry[1]:
        flag = None
        if best_val <= alpha_original:
            flag = StateValueFlag.UPPERBOUND
        elif best_val >= beta_original:
            flag = StateValueFlag.LOWERBOUND
        else:
            flag = StateValueFlag.EXACT

        transposition_table[zobrist_key] = (best_val, depth, flag, best_move)


    return best_val