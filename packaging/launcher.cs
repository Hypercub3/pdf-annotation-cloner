using System;
using System.Collections.Generic;
using System.Diagnostics;
using System.IO;
using System.Text;
using System.Windows.Forms;

namespace PdfClonerLauncher
{
    internal static class Program
    {
        [STAThread]
        private static int Main(string[] args)
        {
            string rootDir = AppDomain.CurrentDomain.BaseDirectory.TrimEnd('\\');
            bool smokeTest = false;
            foreach (string arg in args)
            {
                if (string.Equals(arg, "--smoke-test", StringComparison.OrdinalIgnoreCase))
                {
                    smokeTest = true;
                    break;
                }
            }

            string forwardedArgs = BuildArguments(args);
            string fileName;
            string arguments;
            bool createNoWindow = false;
            bool usePythonEnv = false;

            string srcApp = Path.Combine(rootDir, "src", "pdf_cloner", "gui", "app.py");
            string venvPythonW = Path.Combine(rootDir, ".venv", "Scripts", "pythonw.exe");
            string venvPython = Path.Combine(rootDir, ".venv", "Scripts", "python.exe");
            string distExe = Path.Combine(rootDir, "dist", "PDFAnnotationCloner", "PDFAnnotationCloner.exe");

            bool hasSource = File.Exists(srcApp);
            string pathPythonW = hasSource ? FindOnPath("pythonw.exe") : null;
            string pathPython = hasSource ? FindOnPath("python.exe") : null;

            if (hasSource && File.Exists(venvPythonW))
            {
                fileName = venvPythonW;
                arguments = CombineModuleArgs(forwardedArgs);
                usePythonEnv = true;
            }
            else if (hasSource && File.Exists(venvPython))
            {
                fileName = venvPython;
                arguments = CombineModuleArgs(forwardedArgs);
                createNoWindow = true;
                usePythonEnv = true;
            }
            else if (hasSource && pathPythonW != null)
            {
                fileName = pathPythonW;
                arguments = CombineModuleArgs(forwardedArgs);
                usePythonEnv = true;
            }
            else if (hasSource && pathPython != null)
            {
                fileName = pathPython;
                arguments = CombineModuleArgs(forwardedArgs);
                createNoWindow = true;
                usePythonEnv = true;
            }
            else if (File.Exists(distExe))
            {
                fileName = distExe;
                arguments = forwardedArgs;
            }
            else
            {
                MessageBox.Show(
                    "Could not find Python (.venv or PATH) to run src\\pdf_cloner\\gui\\app.py, nor dist\\PDFAnnotationCloner\\PDFAnnotationCloner.exe.",
                    "PDF Annotation Cloner",
                    MessageBoxButtons.OK,
                    MessageBoxIcon.Error
                );
                return 1;
            }

            var psi = new ProcessStartInfo
            {
                FileName = fileName,
                Arguments = arguments,
                WorkingDirectory = rootDir,
                UseShellExecute = false,
                CreateNoWindow = createNoWindow
            };

            if (string.IsNullOrEmpty(psi.EnvironmentVariables["PDF_CLONER_HOME"]))
            {
                psi.EnvironmentVariables["PDF_CLONER_HOME"] = rootDir;
            }

            if (usePythonEnv)
            {
                string srcDir = Path.Combine(rootDir, "src");
                string existingPyPath = psi.EnvironmentVariables["PYTHONPATH"];
                psi.EnvironmentVariables["PYTHONPATH"] = string.IsNullOrEmpty(existingPyPath)
                    ? srcDir
                    : srcDir + ";" + existingPyPath;
            }

            try
            {
                using (Process proc = Process.Start(psi))
                {
                    if (proc == null)
                    {
                        MessageBox.Show(
                            "Failed to start PDF Annotation Cloner.",
                            "PDF Annotation Cloner",
                            MessageBoxButtons.OK,
                            MessageBoxIcon.Error
                        );
                        return 1;
                    }

                    if (smokeTest)
                    {
                        proc.WaitForExit();
                        return proc.ExitCode;
                    }
                }
                return 0;
            }
            catch (Exception ex)
            {
                MessageBox.Show(
                    "Failed to launch PDF Annotation Cloner:\n\n" + ex.Message,
                    "PDF Annotation Cloner",
                    MessageBoxButtons.OK,
                    MessageBoxIcon.Error
                );
                return 1;
            }
        }

        private static string CombineModuleArgs(string forwardedArgs)
        {
            return string.IsNullOrEmpty(forwardedArgs)
                ? "-m pdf_cloner.gui.app"
                : "-m pdf_cloner.gui.app " + forwardedArgs;
        }

        private static string FindOnPath(string exeName)
        {
            string pathEnv = Environment.GetEnvironmentVariable("PATH") ?? string.Empty;
            foreach (string dir in pathEnv.Split(';'))
            {
                string trimmed = dir.Trim().Trim('"');
                if (string.IsNullOrEmpty(trimmed) || trimmed.IndexOf("\\WindowsApps", StringComparison.OrdinalIgnoreCase) >= 0)
                {
                    continue;
                }
                try
                {
                    string candidate = Path.Combine(trimmed, exeName);
                    if (File.Exists(candidate))
                    {
                        return candidate;
                    }
                }
                catch
                {
                    // Ignore invalid PATH entries
                }
            }
            return null;
        }

        private static string BuildArguments(string[] args)
        {
            if (args == null || args.Length == 0)
            {
                return string.Empty;
            }
            var quoted = new List<string>(args.Length);
            foreach (string a in args)
            {
                quoted.Add(QuoteWindowsArg(a));
            }
            return string.Join(" ", quoted);
        }

        private static string QuoteWindowsArg(string arg)
        {
            if (string.IsNullOrEmpty(arg))
            {
                return "\"\"";
            }
            bool needsQuotes = false;
            foreach (char c in arg)
            {
                if (char.IsWhiteSpace(c) || c == '"')
                {
                    needsQuotes = true;
                    break;
                }
            }
            if (!needsQuotes)
            {
                return arg;
            }

            var sb = new StringBuilder();
            sb.Append('"');
            int backslashes = 0;
            foreach (char c in arg)
            {
                if (c == '\\')
                {
                    backslashes++;
                }
                else if (c == '"')
                {
                    sb.Append('\\', backslashes * 2 + 1);
                    sb.Append('"');
                    backslashes = 0;
                }
                else
                {
                    if (backslashes > 0)
                    {
                        sb.Append('\\', backslashes);
                        backslashes = 0;
                    }
                    sb.Append(c);
                }
            }
            if (backslashes > 0)
            {
                sb.Append('\\', backslashes * 2);
            }
            sb.Append('"');
            return sb.ToString();
        }
    }
}
