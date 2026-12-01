import sys
import chess
from engine import find_best_move, find_best_move_time_limited, load_engine_settings


def parse_setoption(tokens: list[str], engine_settings: dict) -> None:
    if "name" not in tokens or "value" not in tokens:
        return

    name_idx = tokens.index("name") + 1
    val_idx = tokens.index("value")
    opt_name = " ".join(tokens[name_idx:val_idx]).lower()
    opt_val = " ".join(tokens[val_idx + 1 :]).strip()

    if opt_name == "non deterministic moves":
        engine_settings["non_deterministic_moves"] = opt_val.lower() == "true"

    elif opt_name == "temperature beta":
        try:
            val = float(opt_val)
            engine_settings["temperature_beta"] = max(2.0, min(20.0, val))
        except ValueError:
            print(f"info string Invalid Temperature_Beta '{opt_val}', keeping {engine_settings['temperature_beta']}", flush=True)

    elif opt_name == "score margin":
        try:
            val = float(opt_val)
            engine_settings["score_margin"] = max(0.0, val)
        except ValueError:
            print(f"info string Invalid Score_Margin '{opt_val}', keeping {engine_settings['score_margin']}", flush=True)

    elif opt_name == "verbose":
        engine_settings["verbose"] = opt_val.lower() == "true"



def parse_go_params(tokens: list[str]) -> dict[str, int]:
    params = {}
    int_keys = {"depth", "movetime", "wtime", "btime", "winc", "binc", "movestogo"}
    i = 1
    while i < len(tokens):
        key = tokens[i]
        if key in int_keys and i + 1 < len(tokens):
            try:
                params[key] = int(tokens[i + 1])
            except ValueError:
                pass
            i += 2
        else:
            i += 1
    return params



def compute_time_limit_sec(params: dict[str, int], turn: chess.Color) -> float | None:
    # fixed time per move command, ex: 'go movetime 2000'
    if "movetime" in params:
        return max(0.05, params["movetime"] / 1000.0)

    # standard clock, ex: 'go wtime 300000 btime 300000 winc 3000 binc 3000'
    time_key = "wtime" if turn == chess.WHITE else "btime"
    inc_key = "winc" if turn == chess.WHITE else "binc"

    if time_key in params:
        my_time_sec = max(0.0, params[time_key] / 1000.0)
        my_inc_sec = max(0.0, params.get(inc_key, 0) / 1000.0)

        # divide remaining clock across moves to next time control (or ~30 moves for sudden death)
        moves_left = params.get("movestogo", 30)
        allocated = (my_time_sec / max(1, moves_left + 1)) + 0.8 * my_inc_sec

        # never spend more than 80% of remaining clock on a single move
        return max(0.05, min(allocated, my_time_sec * 0.8))

    return None


def main():
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(line_buffering=True)

    board = chess.Board()
    engine_settings = load_engine_settings()
    transp_table = {}

    for raw_line in sys.stdin:
        tokens = raw_line.strip().split()
        if not tokens:
            continue

        cmd = tokens[0]

        if cmd == "uci":
            print("id name MyPythonEngine")
            print("id author YourName")
            print(f"option name Non Deterministic Moves type check default {str(engine_settings['non_deterministic_moves']).lower()}")
            print(f"option name Temperature Beta type string default {engine_settings['temperature_beta']}")
            print(f"option name Score Margin type string default {engine_settings['score_margin']}")
            print(f"option name Verbose type check default {str(engine_settings['verbose']).lower()}")
            print("uciok", flush=True)

        elif cmd == "setoption":
            parse_setoption(tokens, engine_settings)
            print(f"info string configs: {engine_settings}")
            sys.stdout.flush()

        elif cmd == "isready":
            print("readyok", flush=True)

        elif cmd == "ucinewgame":
            board.reset()
            transp_table.clear()

        elif cmd == "position":
            if "moves" in tokens:
                moves_idx = tokens.index("moves")
                pos_tokens = tokens[1:moves_idx]
                moves = tokens[moves_idx + 1 :]
            else:
                pos_tokens = tokens[1:]
                moves = []

            if pos_tokens[0] == "startpos":
                board.reset()
            elif pos_tokens[0] == "fen":
                board.set_fen(" ".join(pos_tokens[1:]))

            for uci_move in moves:
                board.push_uci(uci_move)

        elif cmd == "go":
            params = parse_go_params(tokens)
            time_limit_sec = compute_time_limit_sec(params, board.turn)

            if time_limit_sec is not None:
                max_depth = params.get("depth", 20)
                best_move = find_best_move_time_limited(
                    board,
                    max_depth=max_depth,
                    time_limit_sec=time_limit_sec,
                    transposition_table=transp_table,
                    settings=engine_settings,
                )
            else:
                depth = params.get("depth", 4)
                best_move = find_best_move(
                    board,
                    depth=depth,
                    transposition_table=transp_table,
                    settings=engine_settings,
                )

            move_str = best_move.uci() if best_move else "0000"
            print(f"bestmove {move_str}", flush=True)

        elif cmd == "quit":
            break


if __name__ == "__main__":
    main()