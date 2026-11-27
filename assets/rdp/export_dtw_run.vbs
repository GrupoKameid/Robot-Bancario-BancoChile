Option Explicit

Dim action, runId, controlPath, dbPath, baselineId, expectedCompany, expectedServer, expectedUser, dtwExitCode
Dim fso, cn, openError, latest, rs, currentId, currentCompany, currentServer, currentUser
Dim found, selectedId, selectedDate, selectedUsername, selectedCompany, selectedServer, selectedErrorPath
Dim selectedMode, totalRecord, addSuccess, addFailed, updateSuccess, updateFailed, delFlag
Dim detailCount, detailSuccess, detailFailed, detailQueryError, detailSql, rsDetails, detailQueryOk
Dim resultPath, baselinePath, errorPath, ologCsvPath, log1CsvPath, recentOlogCsvPath, i, provider

If WScript.Arguments.Count < 4 Then
    WScript.Echo "ERROR: argumentos insuficientes."
    WScript.Quit 2
End If

action = UCase(Trim(WScript.Arguments(0)))
runId = Trim(WScript.Arguments(1))
controlPath = Trim(WScript.Arguments(2))
dbPath = Trim(WScript.Arguments(3))
Set fso = CreateObject("Scripting.FileSystemObject")
Set cn = Nothing

If Not fso.FolderExists(controlPath) Then Fail "No existe la carpeta de control OneDrive: " & controlPath, 2
If Not fso.FileExists(dbPath) Then Fail "No existe dtw.mdb: " & dbPath, 2

Set cn = OpenDatabase(dbPath, openError)
If cn Is Nothing Then Fail "No se pudo abrir dtw.mdb. " & openError, 3

If action = "BASELINE" Then
    ExportBaseline
ElseIf action = "RESULT" Then
    If WScript.Arguments.Count < 9 Then Fail "Faltan argumentos para exportar el resultado.", 2
    baselineId = Trim(WScript.Arguments(4))
    expectedCompany = Trim(WScript.Arguments(5))
    expectedServer = Trim(WScript.Arguments(6))
    expectedUser = Trim(WScript.Arguments(7))
    dtwExitCode = Trim(WScript.Arguments(8))
    ExportResult
Else
    Fail "Accion no reconocida: " & action, 2
End If

cn.Close
Set cn = Nothing
WScript.Quit 0

Function OpenDatabase(path, ByRef errorText)
    Dim providers, idx, currentProvider, connection
    providers = Array("Microsoft.Jet.OLEDB.4.0", "Microsoft.ACE.OLEDB.12.0", "Microsoft.ACE.OLEDB.16.0")
    errorText = ""
    For idx = 0 To UBound(providers)
        currentProvider = providers(idx)
        On Error Resume Next
        Set connection = CreateObject("ADODB.Connection")
        connection.Open "Provider=" & currentProvider & ";Data Source=" & path & ";Mode=Read;Persist Security Info=False;"
        If Err.Number = 0 Then
            On Error GoTo 0
            Set OpenDatabase = connection
            Exit Function
        End If
        errorText = currentProvider & ": " & Err.Description
        Err.Clear
        On Error GoTo 0
        Set connection = Nothing
    Next
    Set OpenDatabase = Nothing
End Function

Sub ExportBaseline
    Dim query, baselineIdValue, baselineDate, outPath, lines
    query = "SELECT TOP 1 * FROM [OLOG] ORDER BY [LogID] DESC"
    On Error Resume Next
    Set rs = cn.Execute(query)
    If Err.Number <> 0 Then
        detailQueryError = Err.Description
        Err.Clear
        On Error GoTo 0
        Fail "No se pudo consultar OLOG para crear la linea base: " & detailQueryError, 4
    End If
    On Error GoTo 0
    baselineIdValue = "0"
    baselineDate = ""
    If Not rs.EOF Then
        baselineIdValue = FieldText(rs, "LogID")
        baselineDate = FieldText(rs, "DateTime")
        If Not IsNumeric(baselineIdValue) Then Fail "OLOG devolvio un LogID no numerico en la linea base.", 5
    End If
    rs.Close
    outPath = controlPath & "\sap-dtw-baseline-" & runId & ".txt"
    lines = Array( _
        "RUN_ID=" & runId, _
        "STATE=BASELINE_READY", _
        "BASELINE_LOG_ID=" & baselineIdValue, _
        "BASELINE_DATETIME=" & CleanValue(baselineDate) _
    )
    WriteLinesAtomic outPath, lines
    WScript.Echo "BASELINE_READY LogID=" & baselineIdValue
End Sub

Sub ExportResult
    Dim query, resultLines, logIdNumber, latestIdNumber, detailSuccessFlag, sfFlag
    Dim tempRs, rowLogId, rowDate, rowCompany, rowServer, rowUser, detailRows
    Dim resultState, selectedRow, fieldNames, fieldValues, fieldIndex

    If Not IsNumeric(baselineId) Then Fail "BASELINE_LOG_ID no es numerico.", 6
    latestIdNumber = CLng(baselineId)
    found = False
    query = "SELECT TOP 100 * FROM [OLOG] ORDER BY [LogID] DESC"
    On Error Resume Next
    Set rs = cn.Execute(query)
    If Err.Number <> 0 Then
        detailQueryError = Err.Description
        Err.Clear
        On Error GoTo 0
        Fail "No se pudo consultar OLOG despues de la importacion: " & detailQueryError, 7
    End If
    On Error GoTo 0

    Do Until rs.EOF
        rowLogId = FieldText(rs, "LogID")
        If IsNumeric(rowLogId) Then
            logIdNumber = CLng(rowLogId)
            rowCompany = FieldText(rs, "Company")
            rowServer = FieldText(rs, "Server")
            rowUser = FieldText(rs, "Username")
            If logIdNumber > latestIdNumber _
                And SameText(rowCompany, expectedCompany) _
                And SameText(rowServer, expectedServer) _
                And SameText(rowUser, expectedUser) Then
                found = True
                selectedId = rowLogId
                selectedDate = FieldText(rs, "DateTime")
                selectedUsername = rowUser
                selectedCompany = rowCompany
                selectedServer = rowServer
                selectedErrorPath = FieldText(rs, "ErrorFilePath")
                selectedMode = FieldText(rs, "CUMMode")
                totalRecord = FieldText(rs, "TotalRecord")
                addSuccess = FieldText(rs, "AddSucCnt")
                addFailed = FieldText(rs, "AddFaiCnt")
                updateSuccess = FieldText(rs, "UpdSucCnt")
                updateFailed = FieldText(rs, "UpdFaiCnt")
                delFlag = FieldText(rs, "DelFlag")
                Exit Do
            End If
        End If
        rs.MoveNext
    Loop
    rs.Close

    resultPath = controlPath & "\sap-dtw-result-" & runId & ".txt"
    errorPath = controlPath & "\sap-dtw-error-" & runId & ".txt"
    ologCsvPath = controlPath & "\dtw_olog_run_" & runId & ".csv"
    log1CsvPath = controlPath & "\dtw_log1_run_" & runId & ".csv"
    recentOlogCsvPath = controlPath & "\dtw_olog_recent_" & runId & ".csv"

    If Not found Then
        ExportRecentOlog recentOlogCsvPath, 20
        resultLines = Array( _
            "RUN_ID=" & runId, _
            "STATE=NO_NEW_LOG", _
            "BASELINE_LOG_ID=" & baselineId, _
            "EXPECTED_COMPANY=" & CleanValue(expectedCompany), _
            "EXPECTED_SERVER=" & CleanValue(expectedServer), _
            "EXPECTED_USER=" & CleanValue(expectedUser), _
            "DTW_EXIT_CODE=" & dtwExitCode, _
            "DIAGNOSTIC_OLOG_PATH=" & recentOlogCsvPath _
        )
        WriteLinesAtomic resultPath, resultLines
        WScript.Echo "NO_NEW_LOG despues de la linea base " & baselineId & ". Diagnostico: " & recentOlogCsvPath
        Exit Sub
    End If

    detailCount = 0
    detailSuccess = 0
    detailFailed = 0
    detailQueryError = ""
    Set rsDetails = Nothing
    detailSql = "SELECT * FROM [LOG1] WHERE [LogID] = '" & Replace(CStr(selectedId), "'", "''") & "'"
    On Error Resume Next
    Set rsDetails = cn.Execute(detailSql)
    If Err.Number <> 0 Then
        detailQueryError = Err.Description
        Err.Clear
        Set rsDetails = Nothing
    ElseIf Not rsDetails Is Nothing Then
        If rsDetails.EOF Then Set rsDetails = Nothing
    End If
    On Error GoTo 0

    If rsDetails Is Nothing Then
        detailSql = "SELECT * FROM [LOG1] WHERE [LogID] = " & CStr(CLng(selectedId))
        On Error Resume Next
        Set rsDetails = cn.Execute(detailSql)
        If Err.Number <> 0 Then
            detailQueryError = detailQueryError & " | Reintento numerico: " & Err.Description
            Err.Clear
            Set rsDetails = Nothing
        End If
        On Error GoTo 0
    End If

    detailQueryOk = Not (rsDetails Is Nothing)
    If detailQueryOk Then
        ExportLog1AndCount rsDetails, log1CsvPath, detailCount, detailSuccess, detailFailed
        rsDetails.Close
    End If

    resultLines = Array( _
        "RUN_ID=" & runId, _
        "STATE=RESULT_READY", _
        "BASELINE_LOG_ID=" & baselineId, _
        "LOG_ID=" & selectedId, _
        "DATETIME=" & CleanValue(selectedDate), _
        "USERNAME=" & CleanValue(selectedUsername), _
        "COMPANY=" & CleanValue(selectedCompany), _
        "SERVER=" & CleanValue(selectedServer), _
        "ERROR_FILE_PATH=" & CleanValue(selectedErrorPath), _
        "CUMMODE=" & CleanValue(selectedMode), _
        "TOTAL_RECORD=" & CleanValue(totalRecord), _
        "ADD_SUCCESS=" & CleanValue(addSuccess), _
        "ADD_FAILED=" & CleanValue(addFailed), _
        "UPDATE_SUCCESS=" & CleanValue(updateSuccess), _
        "UPDATE_FAILED=" & CleanValue(updateFailed), _
        "DEL_FLAG=" & CleanValue(delFlag), _
        "DETAIL_QUERY_OK=" & CStr(detailQueryOk), _
        "DETAIL_QUERY_ERROR=" & CleanValue(detailQueryError), _
        "DETAIL_COUNT=" & CStr(detailCount), _
        "DETAIL_SUCCESS=" & CStr(detailSuccess), _
        "DETAIL_FAILED=" & CStr(detailFailed), _
        "DTW_EXIT_CODE=" & dtwExitCode _
    )
    WriteLinesAtomic resultPath, resultLines
    WScript.Echo "RESULT_READY LogID=" & selectedId & " TotalRecord=" & totalRecord & " DetailCount=" & detailCount
End Sub

Function FieldText(recordset, fieldName)
    Dim value
    On Error Resume Next
    value = recordset.Fields(fieldName).Value
    If Err.Number <> 0 Then
        Err.Clear
        FieldText = ""
    ElseIf IsNull(value) Or IsEmpty(value) Then
        FieldText = ""
    Else
        FieldText = Trim(CStr(value))
    End If
    On Error GoTo 0
End Function

Function IsTrue(value)
    Dim text
    text = LCase(Trim(CStr(value)))
    IsTrue = (text = "true" Or text = "verdadero" Or text = "1" Or text = "-1" Or text = "yes" Or text = "si")
End Function

Function SameText(leftValue, rightValue)
    SameText = (LCase(Trim(CStr(leftValue))) = LCase(Trim(CStr(rightValue))))
End Function

Function CleanValue(value)
    Dim text
    text = CStr(value)
    text = Replace(text, vbCr, " ")
    text = Replace(text, vbLf, " ")
    text = Replace(text, "=", "-")
    CleanValue = Trim(text)
End Function

Function Csv(value)
    Dim text
    text = CStr(value)
    text = Replace(text, Chr(34), Chr(34) & Chr(34))
    Csv = Chr(34) & text & Chr(34)
End Function

Sub ExportRecentOlog(path, maxRows)
    Dim diagnosticRs, query, output, fieldIndex, line, value, rowCount
    query = "SELECT TOP " & CStr(CLng(maxRows)) & " * FROM [OLOG] ORDER BY [LogID] DESC"
    On Error Resume Next
    Set diagnosticRs = cn.Execute(query)
    If Err.Number <> 0 Then
        detailQueryError = "No se pudo exportar OLOG reciente: " & Err.Description
        Err.Clear
        On Error GoTo 0
        Exit Sub
    End If
    On Error GoTo 0
    Set output = fso.CreateTextFile(path, True, True)
    line = ""
    For fieldIndex = 0 To diagnosticRs.Fields.Count - 1
        If fieldIndex > 0 Then line = line & ","
        line = line & Csv(diagnosticRs.Fields(fieldIndex).Name)
    Next
    output.WriteLine line
    rowCount = 0
    Do Until diagnosticRs.EOF Or rowCount >= CLng(maxRows)
        line = ""
        For fieldIndex = 0 To diagnosticRs.Fields.Count - 1
            If fieldIndex > 0 Then line = line & ","
            value = diagnosticRs.Fields(fieldIndex).Value
            If IsNull(value) Or IsEmpty(value) Then value = ""
            line = line & Csv(value)
        Next
        output.WriteLine line
        rowCount = rowCount + 1
        diagnosticRs.MoveNext
    Loop
    output.Close
    diagnosticRs.Close
End Sub

Sub ExportLog1AndCount(recordset, path, ByRef rowCount, ByRef successCount, ByRef failedCount)
    Dim output, fieldIndex, line, value, isSuccess, isLoaded
    Set output = fso.CreateTextFile(path, True, True)
    line = ""
    For fieldIndex = 0 To recordset.Fields.Count - 1
        If fieldIndex > 0 Then line = line & ","
        line = line & Csv(recordset.Fields(fieldIndex).Name)
    Next
    output.WriteLine line
    rowCount = 0
    successCount = 0
    failedCount = 0
    Do Until recordset.EOF
        line = ""
        For fieldIndex = 0 To recordset.Fields.Count - 1
            If fieldIndex > 0 Then line = line & ","
            value = recordset.Fields(fieldIndex).Value
            If IsNull(value) Or IsEmpty(value) Then value = ""
            line = line & Csv(value)
        Next
        output.WriteLine line
        rowCount = rowCount + 1
        isSuccess = (FieldText(recordset, "StatusID") = "1")
        isLoaded = IsTrue(FieldText(recordset, "SFLoadFlag"))
        If isSuccess And isLoaded Then
            successCount = successCount + 1
        Else
            failedCount = failedCount + 1
        End If
        recordset.MoveNext
    Loop
    output.Close
End Sub

Sub WriteLinesAtomic(path, lines)
    Dim temporaryPath, output, lineIndex
    temporaryPath = path & ".tmp"
    Set output = fso.CreateTextFile(temporaryPath, True, False)
    For lineIndex = 0 To UBound(lines)
        output.WriteLine lines(lineIndex)
    Next
    output.Close
    If fso.FileExists(path) Then fso.DeleteFile path, True
    fso.MoveFile temporaryPath, path
End Sub

Sub Fail(message, exitCode)
    Dim path, output, lines
    path = controlPath & "\sap-dtw-error-" & runId & ".txt"
    If Not fso.FolderExists(controlPath) Then
        WScript.Echo "ERROR: " & message
    Else
        lines = Array("RUN_ID=" & runId, "ERROR=" & CleanValue(message))
        WriteLinesAtomic path, lines
        WScript.Echo "ERROR: " & message
    End If
    On Error Resume Next
    If Not cn Is Nothing Then cn.Close
    On Error GoTo 0
    WScript.Quit exitCode
End Sub
