// Export decompiled C for all (or name-filtered) functions.
// Args: <out.c or existing dir (writes <dir>/<program>.c)> [name-filter-regex] [max]
import ghidra.app.script.GhidraScript;
import ghidra.app.decompiler.*;
import ghidra.program.model.listing.*;
import java.io.*;
import java.util.regex.*;

public class DecompileExport extends GhidraScript {
    @Override
    public void run() throws Exception {
        String[] a = getScriptArgs();
        String out = a[0];
        if (new File(out).isDirectory()) out = new File(out, currentProgram.getName() + ".c").getPath();
        Pattern filt = a.length > 1 && !a[1].isEmpty() ? Pattern.compile(a[1]) : null;
        int max = a.length > 2 ? Integer.parseInt(a[2]) : Integer.MAX_VALUE;
        DecompInterface di = new DecompInterface();
        di.openProgram(currentProgram);
        int n = 0;
        try (PrintWriter w = new PrintWriter(new FileWriter(out))) {
            w.println("/* imagebase: " + currentProgram.getImageBase() + " */");
            for (Function f : currentProgram.getFunctionManager().getFunctions(true)) {
                if (f.isThunk() || f.isExternal()) continue;
                String nm = f.getName(true);
                if (filt != null && !filt.matcher(nm).find()) continue;
                DecompileResults r = di.decompileFunction(f, 120, monitor);
                w.println("\n/* " + nm + " @ " + f.getEntryPoint() + " */");
                w.println(r.decompileCompleted() ? r.getDecompiledFunction().getC() : "/* decompile failed */");
                if (++n >= max) break;
            }
            w.println("/* exported " + n + " functions */");
        }
        di.dispose();
    }
}
